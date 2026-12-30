# Security Policy

## Supported Versions

| Version | Supported          |
| ------- | ------------------ |
| 0.1.x   | :white_check_mark: |

## Reporting a Vulnerability

If you discover a security vulnerability in `focus-lint` (for example, unsafe parsing of untrusted CSV, JSON, or NDJSON exports, denial-of-service vectors, or unexpected filesystem access), please report it privately rather than opening a public issue.

- **Email:** `harish118726@gmail.com`
- **GitHub:** Open a private security advisory under the **Security** tab of `Harish118726/focus-lint` (if enabled).

Please include:
1. A concise description of the issue and potential impact.
2. Steps to reproduce, ideally with a minimal anonymized sample input.
3. The Python version and `focus-lint --version` output.

We will acknowledge reports as quickly as possible and coordinate a fix before public disclosure.

## Scope Notes

`focus-lint` runs fully offline using only the Python standard library. It does not transmit billing data over the network, require cloud credentials, or execute dynamic code from input files.
