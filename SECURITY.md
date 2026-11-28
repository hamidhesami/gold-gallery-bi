# Security and responsible collection

- Never commit credentials, cookies, session data, `.env`, raw HTML/JSON or crawl databases.
- Respect `robots.txt`, rate limits, retry limits and website terms.
- Do not run full crawls in CI.
- Report a suspected credential or sensitive-data leak privately to the repository owner.
- Before publishing a repository or release, scan tracked files and inspect every file above 20 MB.
