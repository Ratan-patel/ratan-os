"""Stdlib unit tests for ratan-audit v1.7.0, sentinel-audit, and ratan-ai hardening."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
import uuid

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
RATAN_AUDIT_LITE = REPO_ROOT / "lite/config/includes.chroot/usr/local/bin/ratan-audit"
RATAN_AUDIT_AI = REPO_ROOT / "lite-ai/config/includes.chroot/usr/local/bin/ratan-audit"
SENTINEL_AUDIT = REPO_ROOT / "config/includes.chroot/usr/local/bin/sentinel-audit"
RATAN_AI = REPO_ROOT / "lite-ai/config/includes.chroot/usr/local/bin/ratan-ai"

CDX16_ASSET_TYPES = {"algorithm", "certificate", "protocol", "related-crypto-material"}
CDX16_PRIMITIVES = {
    "drbg",
    "mac",
    "block-cipher",
    "stream-cipher",
    "signature",
    "hash",
    "pke",
    "xof",
    "kdf",
    "key-agree",
    "kem",
    "ae",
    "combiner",
    "other",
    "unknown",
}
CDX16_PROTOCOLS = {"tls", "ssh", "ipsec", "ike", "sstp", "wpa", "other", "unknown"}


def extract_parser_code() -> str:
    text = RATAN_AUDIT_LITE.read_text(encoding="utf-8")
    m = re.search(r"<<'PY'\n(.*?)\nPY", text, re.DOTALL)
    if not m:
        raise RuntimeError("Could not locate embedded Python parser in ratan-audit")
    return m.group(1)


def run_parser(report_path: pathlib.Path) -> dict[str, pathlib.Path]:
    code = extract_parser_code()
    res = subprocess.run(
        [sys.executable, "-c", code, str(report_path), "1", "1", "1", "1", "1", "1"],
        check=True,
        capture_output=True,
        text=True,
    )
    if "JSON summary saved to:" not in res.stdout:
        raise RuntimeError(f"Unexpected parser stdout: {res.stdout}")
    stem = str(report_path).removesuffix(".txt")
    return {
        "json": pathlib.Path(stem + ".json"),
        "cbom": pathlib.Path(stem + ".cbom.json"),
        "sarif": pathlib.Path(stem + ".sarif.json"),
        "md": pathlib.Path(stem + ".md"),
        "csv": pathlib.Path(stem + ".csv"),
        "html": pathlib.Path(stem + ".html"),
    }


class TestRatanAudit(unittest.TestCase):
    def test_lite_and_lite_ai_byte_identical(self) -> None:
        self.assertEqual(RATAN_AUDIT_LITE.read_bytes(), RATAN_AUDIT_AI.read_bytes())

    def test_cbom_schema_valid_and_pqc_levels(self) -> None:
        report = """\
Ratan OS Lite Defensive Audit v1.7.0
== Listening sockets ==
== Firewall ==
Status: active
Default: deny (incoming), allow (outgoing)
== SSH hardening ==
PermitRootLogin no
== Crypto / PQC readiness (OpenSSL & OpenSSH) ==
openssl: OpenSSL 3.5.0 8 Apr 2025 (Library: OpenSSL 3.5.0 8 Apr 2025)
ssh: OpenSSH_9.9p1 Debian-1, OpenSSL 3.5.0
ssh-kex-supported: curve25519-sha256@libssh.org
ssh-kex-supported: mlkem512
ssh-kex-supported: mlkem768x25519-sha256
ssh-kex-supported: mlkem1024
ssh-kex-supported: sntrup761x25519-sha512@openssh.com
ssh-kex-enabled-source: sshd -T
ssh-kex-enabled: mlkem768x25519-sha256
ssh-kex-enabled: curve25519-sha256@libssh.org
openssl-kem: X25519MLKEM768 @ default
openssl-sig: { 2.16.840.1.101.3.4.3.17, ML-DSA-44 } @ default
openssl-sig: { 2.16.840.1.101.3.4.3.18, ML-DSA-65 } @ default
openssl-sig: { 2.16.840.1.101.3.4.3.19, ML-DSA-87 } @ default
openssl-sig: HMAC @ default
== Package updates ==
"""
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "audit.txt"
            p.write_text(report, encoding="utf-8")
            out = run_parser(p)

            summary = json.loads(out["json"].read_text(encoding="utf-8"))
            self.assertEqual(summary["version"], "1.7.0")
            self.assertTrue(summary["pqc_ssh_kex_supported"])
            self.assertTrue(summary["pqc_ssh_kex_enabled"])
            self.assertTrue(summary["pqc_openssl_available"])
            self.assertEqual(summary["firewall_status"], "active")
            self.assertEqual(summary["hardening_score"], 100)

            cbom = json.loads(out["cbom"].read_text(encoding="utf-8"))
            self.assertEqual(cbom["$schema"], "http://cyclonedx.org/schema/bom-1.6.schema.json")
            self.assertEqual(cbom["bomFormat"], "CycloneDX")
            self.assertEqual(cbom["specVersion"], "1.6")
            self.assertTrue(cbom["serialNumber"].startswith("urn:uuid:"))
            uuid.UUID(cbom["serialNumber"].removeprefix("urn:uuid:"))

            by_name = {c["name"]: c for c in cbom["components"]}
            self.assertEqual(by_name["openssl"]["type"], "library")
            self.assertEqual(by_name["openssl"]["version"], "3.5.0")
            self.assertEqual(by_name["openssh"]["type"], "application")
            self.assertEqual(by_name["openssh"]["version"], "9.9p1")

            for comp in cbom["components"]:
                if comp["type"] == "cryptographic-asset":
                    cp = comp["cryptoProperties"]
                    self.assertIn(cp["assetType"], CDX16_ASSET_TYPES)
                    self.assertNotEqual(cp["assetType"], "library")
                    if cp["assetType"] == "algorithm":
                        ap = cp["algorithmProperties"]
                        self.assertIn(ap["primitive"], CDX16_PRIMITIVES)
                        if "nistQuantumSecurityLevel" in ap:
                            self.assertIn(ap["nistQuantumSecurityLevel"], range(7))
                    elif cp["assetType"] == "protocol":
                        self.assertIn(cp["protocolProperties"]["type"], CDX16_PROTOCOLS)

            # Specific algorithm assertions.
            c25519 = by_name["curve25519-sha256@libssh.org"]
            self.assertEqual(c25519["cryptoProperties"]["assetType"], "algorithm")
            self.assertEqual(c25519["cryptoProperties"]["algorithmProperties"]["primitive"], "key-agree")
            self.assertEqual(c25519["cryptoProperties"]["algorithmProperties"]["nistQuantumSecurityLevel"], 0)

            self.assertEqual(by_name["mlkem512"]["cryptoProperties"]["algorithmProperties"]["nistQuantumSecurityLevel"], 1)
            self.assertEqual(
                by_name["mlkem768x25519-sha256"]["cryptoProperties"]["algorithmProperties"]["nistQuantumSecurityLevel"],
                3,
            )
            self.assertEqual(by_name["mlkem1024"]["cryptoProperties"]["algorithmProperties"]["nistQuantumSecurityLevel"], 5)
            self.assertEqual(by_name["ML-DSA-44"]["cryptoProperties"]["algorithmProperties"]["nistQuantumSecurityLevel"], 2)
            self.assertEqual(by_name["ML-DSA-65"]["cryptoProperties"]["algorithmProperties"]["nistQuantumSecurityLevel"], 3)
            self.assertEqual(by_name["ML-DSA-87"]["cryptoProperties"]["algorithmProperties"]["nistQuantumSecurityLevel"], 5)
            self.assertEqual(
                by_name["X25519MLKEM768"]["cryptoProperties"]["algorithmProperties"]["nistQuantumSecurityLevel"],
                3,
            )
            self.assertEqual(by_name["HMAC"]["cryptoProperties"]["algorithmProperties"]["primitive"], "mac")

            sntrup = by_name["sntrup761x25519-sha512@openssh.com"]
            self.assertNotIn("nistQuantumSecurityLevel", sntrup["cryptoProperties"]["algorithmProperties"])
            props = {pr["name"]: pr["value"] for pr in sntrup["properties"]}
            self.assertEqual(props["ratan-os:pqc-standard"], "non-nist-hybrid")

            self.assertEqual(by_name["SSH"]["cryptoProperties"]["assetType"], "protocol")
            self.assertEqual(by_name["TLS"]["cryptoProperties"]["assetType"], "protocol")

    def test_pqc_exact_matching_and_supported_vs_enabled(self) -> None:
        report = """\
== Crypto / PQC readiness (OpenSSL & OpenSSH) ==
ssh-kex-supported: mlkem768x25519-sha256-fake
ssh-kex-supported: sntrup761x25519-sha512@openssh.com
ssh-kex-enabled: curve25519-sha256
openssl-kem: { 1.2.840.113549.1.1.1, RSA } @ default
"""
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "pqc.txt"
            p.write_text(report, encoding="utf-8")
            out = run_parser(p)
            summary = json.loads(out["json"].read_text(encoding="utf-8"))
            self.assertTrue(summary["pqc_ssh_kex_supported"])
            self.assertFalse(summary["pqc_ssh_kex_enabled"])
            self.assertFalse(summary["pqc_openssl_available"])
            sarif = json.loads(out["sarif"].read_text(encoding="utf-8"))
            levels = {r["ruleId"]: r["level"] for r in sarif["runs"][0]["results"]}
            self.assertEqual(levels["RATAN-OS-PQC-SSH-DISABLED"], "note")
            self.assertEqual(levels["RATAN-OS-PQC-OPENSSL-MISSING"], "note")

    def test_section_scoping_decoy_and_ipaddress_sockets(self) -> None:
        report = """\
== Listening sockets ==
Netid State Recv-Q Send-Q Local Address:Port Peer Address:Port Process
udp UNCONN 0 0 127.0.0.54:53 0.0.0.0:*
tcp LISTEN 0 128 [::1]:8080 [::]:*
tcp LISTEN 0 128 127.0.0.1%lo:631 0.0.0.0:*
tcp LISTEN 0 128 [::ffff:127.0.0.1]:9000 [::]:*
tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:*
tcp LISTEN 0 128 [::]:443 [::]:*
tcp LISTEN 0 128 *:80 *:*
== Failed logins (if available) ==
tcpdump decoy line with [upgradable from: 1.0]
== Package updates ==
curl/trixie 8.12 amd64 [upgradable from: 8.11]
"""
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "sock.txt"
            p.write_text(report, encoding="utf-8")
            out = run_parser(p)
            summary = json.loads(out["json"].read_text(encoding="utf-8"))
            self.assertEqual(summary["listening_lines"], 7)
            self.assertEqual(summary["external_listening_count"], 3)
            self.assertEqual(summary["upgradable_lines"], 1)

    def test_ssh_comments_firewall_sarif_csv_html_md(self) -> None:
        report = """\
== Firewall ==
Status: inactive
== SSH hardening ==
PermitRootLogin yes # insecure override
PermitEmptyPasswords yes
X11Forwarding yes
PasswordAuthentication yes # legacy
PubkeyAuthentication no
MaxAuthTries 10
== World-writable checks (/usr/local/bin, /etc) ==
/etc/world-writable-sample
(truncated: more than 40 world-writable entries found)
== SUID/SGID binaries (top 40) ==
/usr/bin/sudo
== Package updates ==
openssl/trixie 3.5.0 amd64 [upgradable from: 3.4.0]
<script>alert(1)</script>
"""
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "a`b``c.txt"
            p.write_text(report, encoding="utf-8")
            out = run_parser(p)

            summary = json.loads(out["json"].read_text(encoding="utf-8"))
            self.assertTrue(summary["ssh_root_login_enabled"])
            self.assertTrue(summary["ssh_empty_passwords_enabled"])
            self.assertTrue(summary["ssh_x11_forwarding_enabled"])
            self.assertTrue(summary["ssh_password_auth_enabled"])
            self.assertTrue(summary["ssh_pubkey_auth_disabled"])
            self.assertEqual(summary["ssh_max_auth_tries"], 10)
            self.assertTrue(summary["ssh_max_auth_tries_high"])
            self.assertEqual(summary["firewall_status"], "missing")
            self.assertEqual(summary["world_writable_count"], 1)
            self.assertTrue(summary["world_writable_truncated"])
            self.assertEqual(summary["suid_count"], 1)
            self.assertFalse(summary["suid_truncated"])

            sarif = json.loads(out["sarif"].read_text(encoding="utf-8"))
            driver = sarif["runs"][0]["tool"]["driver"]
            self.assertEqual(driver["version"], "1.7.0")
            rule_ids = {r["id"] for r in driver["rules"]}
            for rdef in driver["rules"]:
                self.assertIn("shortDescription", rdef)
                self.assertIn("defaultConfiguration", rdef)
                self.assertIn("help", rdef)

            results = sarif["runs"][0]["results"]
            found_ids = {r["ruleId"] for r in results}
            for expected in (
                "RATAN-OS-UPDATES",
                "RATAN-OS-WORLD-WRITABLE",
                "RATAN-OS-SSH-ROOT-LOGIN",
                "RATAN-OS-SSH-EMPTY-PW",
                "RATAN-OS-SSH-X11",
                "RATAN-OS-SSH-PASSWORD-AUTH",
                "RATAN-OS-SSH-PUBKEY-DISABLED",
                "RATAN-OS-SSH-MAX-AUTH-TRIES",
                "RATAN-OS-FIREWALL-MISSING",
                "RATAN-OS-PQC-SSH-DISABLED",
                "RATAN-OS-PQC-OPENSSL-MISSING",
            ):
                self.assertIn(expected, found_ids)
                self.assertIn(expected, rule_ids)
            for item in results:
                locs = item["locations"]
                self.assertGreaterEqual(len(locs), 1)
                self.assertGreaterEqual(locs[0]["physicalLocation"]["region"]["startLine"], 1)

            with out["csv"].open(encoding="utf-8") as cf:
                rows = dict(csv.reader(cf))
            self.assertEqual(rows["version"], "1.7.0")
            self.assertEqual(rows["pqc_ssh_kex_enabled"], "False")
            self.assertEqual(rows["pqc_openssl_available"], "False")
            self.assertEqual(rows["firewall_status"], "missing")

            html_txt = out["html"].read_text(encoding="utf-8")
            self.assertIn('<meta name="viewport"', html_txt)
            self.assertIn("default-src 'none'; style-src 'unsafe-inline'", html_txt)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_txt)
            self.assertNotIn("<script>alert(1)</script>", html_txt)

            md_txt = out["md"].read_text(encoding="utf-8")
            self.assertIn("```" + str(p) + "```", md_txt)
            self.assertIn("1+ (truncated)", md_txt)

    def test_firewall_weak_and_unknown(self) -> None:
        weak_report = "== Firewall ==\ntable inet filter {\n  chain input {\n    type filter hook input priority 0; policy accept;\n  }\n}\n"
        unk_report = "== Firewall ==\nnft = (unavailable/unprivileged)\nufw = (unavailable/unprivileged)\n"
        with tempfile.TemporaryDirectory() as tmp:
            pw = pathlib.Path(tmp) / "weak.txt"
            pw.write_text(weak_report, encoding="utf-8")
            sw = json.loads(run_parser(pw)["json"].read_text(encoding="utf-8"))
            self.assertEqual(sw["firewall_status"], "weak")

            pu = pathlib.Path(tmp) / "unk.txt"
            pu.write_text(unk_report, encoding="utf-8")
            su = json.loads(run_parser(pu)["json"].read_text(encoding="utf-8"))
            self.assertEqual(su["firewall_status"], "unknown")

    def test_cli_flags_and_sentinel_audit(self) -> None:
        ver = subprocess.run([str(RATAN_AUDIT_LITE), "--version"], check=True, capture_output=True, text=True)
        self.assertIn("1.7.0", ver.stdout)

        bad = subprocess.run([str(RATAN_AUDIT_LITE), "--unknown-flag"], check=False, capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)
        self.assertIn("Usage:", bad.stderr)

        sbad = subprocess.run([str(SENTINEL_AUDIT), "--unknown-flag"], check=False, capture_output=True, text=True)
        self.assertEqual(sbad.returncode, 2)
        self.assertIn("Usage:", sbad.stderr)
        self.assertNotIn("SentinelOS", SENTINEL_AUDIT.read_text(encoding="utf-8"))

    def test_ratan_ai_hardening_smoke(self) -> None:
        bad_port = subprocess.run(
            [str(RATAN_AI), "status"],
            check=False,
            env={**os.environ, "RATAN_AI_PORT": "99999"},
            capture_output=True,
            text=True,
        )
        self.assertEqual(bad_port.returncode, 2)

        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            rt = base / "rt"
            rt.mkdir()
            (rt / "llama-server").write_text('#!/usr/bin/env bash\necho "LD=$LD_LIBRARY_PATH"\n', encoding="utf-8")
            (rt / "llama-cli").write_text('#!/usr/bin/env bash\necho "LD=$LD_LIBRARY_PATH"\n', encoding="utf-8")
            (rt / "llama-server").chmod(0o755)
            (rt / "llama-cli").chmod(0o755)
            model = base / "model.gguf"
            model.write_bytes(b"fake-model-bytes")

            env = {
                k: v
                for k, v in os.environ.items()
                if k != "LD_LIBRARY_PATH"
            }
            env["RATAN_AI_RUNTIME_DIR"] = str(rt)
            env["RATAN_AI_MODEL"] = str(model)

            # Missing .sha256 must fail verification.
            miss = subprocess.run([str(RATAN_AI), "verify"], check=False, env=env, capture_output=True, text=True)
            self.assertEqual(miss.returncode, 4)

            digest = hashlib.sha256(b"fake-model-bytes").hexdigest()
            (base / "model.gguf.sha256").write_text(f"{digest}  model.gguf\n", encoding="utf-8")
            ok = subprocess.run([str(RATAN_AI), "verify"], check=False, env=env, capture_output=True, text=True)
            self.assertEqual(ok.returncode, 0)

            # CLI run with LD_LIBRARY_PATH unset must NOT contain trailing ':'.
            cli = subprocess.run([str(RATAN_AI), "cli"], check=False, env=env, capture_output=True, text=True)
            self.assertEqual(cli.returncode, 0)
            self.assertEqual(cli.stdout.strip(), f"LD={rt}")


if __name__ == "__main__":
    unittest.main()
