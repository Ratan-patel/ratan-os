# Ratan OS Lite — Tool Collections

Ratan OS Lite keeps the minimum boot, network, terminal and XFCE components needed to operate a live security workstation. All other non-essential desktop applications, office suites, media tools, large developer stacks and server services are excluded to preserve a compact ISO.

## Collections

| Collection | Included tools | Intended authorized use |
|---|---|---|
| **Network & Discovery** | Nmap, arp-scan, traceroute | Map approved hosts, network assets and permitted paths. |
| **Web Assessment** | SQLMap, FFUF, Gobuster | Validate scoped web findings and discover approved paths/endpoints with agreed rate limits. |
| **Traffic Analysis** | tcpdump, TShark, MTR | Capture approved traffic, inspect protocols and investigate connectivity. |
| **TLS & Service Review** | SSLScan, WhatWeb, Nmap default checks | Review web technologies, TLS configuration and exposed services. |
| **Host Audit** | Lynis, Debsecan, UFW | Audit local configuration, review package exposure and manage a local firewall. |
| **Triage** | rkhunter, chkrootkit, lsof | Triage local anomalies and inspect files/processes using active sockets. |

## Safety boundary

Tool Collections are for explicitly authorized, rate-limited assessment and defensive work only. The image excludes DDoS/load generation, credential attacks, phishing, malware, stealth/persistence, data exfiltration and destructive payloads.

## Quick launcher

The live session will include the `ratan-collections` command and a desktop launcher. It prints the curated collections and starts no network activity by itself.

## Optional 2026 Authorized Companion Stack

When additional storage and explicit Rules of Engagement (RoE) allow, operators commonly install these upstream open-source tools on top of Ratan OS:

| Domain | Tools | Standards alignment |
|---|---|---|
| **SAST & IaC** | `opengrep`, `checkov`, `kubescape` | OWASP Top 10:2025, ASVS 5.0, SARIF 2.1.0 |
| **Supply Chain & BOM** | `syft`, `grype`, `trivy`, `osv-scanner`, `cosign`, `slsa-verifier`, `scorecard` | CycloneDX 1.7 SBOM/CBOM, OpenVEX v0.2.0, SLSA v1.2, EU CRA Art. 14 |
| **Web, TLS & Recon** | `caido`, `nuclei` v3, `naabu`, `tlsx`, `alterx`, `interactsh-client` | Authorized RoE-gated assessment, hybrid PQC TLS checks |
| **AD / AI / Detection** | `bloodhound-ce`, `garak`, `promptfoo`, `sigma-cli` | MITRE ATT&CK v20 (`TA0005` / `TA0112`), MITRE ATLAS, OWASP ASI01–ASI10 |
