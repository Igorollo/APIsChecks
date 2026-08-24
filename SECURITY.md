# Security policy

## Credentials

Use `keys.env.example` as the template and keep real credentials in the ignored `keys.env` file. Never include secrets in specifications, workflows, traces, reports, screenshots, issues, or pull requests.

The repository runs two complementary checks:

1. `detect-secrets` in pre-commit; and
2. `pipeline/check_no_secrets.py` across all tracked files in CI.

These checks reduce accidental exposure but do not replace provider-side key scoping, rotation, and audit logs.

## Reporting a vulnerability

Do not open a public issue containing credentials or exploit details. Contact the repository owner through the LinkedIn link on the GitHub profile and provide only the minimum information needed to coordinate a private report.

