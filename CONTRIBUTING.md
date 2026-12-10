# Contributing to OutboundOS

Thanks for helping make **OutboundOS** better!

## Ways to Contribute
- **Deliverability & Warmup:** Improve bounce detection, DNS/SPF/DMARC checks, or peer-warmup pacing.
- **Connectors & Importers:** Add presets for additional SMTP/IMAP providers or lead enrichment sources.
- **UI & CLI:** Enhance `/chat`, `/followups`, or `chat.py`.
- **Bug Reports:** Open an issue with your OS, Python version, and steps to reproduce.

## Local Development Setup
1. Fork and clone the repository.
2. Create a virtual environment and install dependencies:
   ```bash
   python -m venv .venv
   source .venv/bin/activate  # Windows: .\.venv\Scripts\activate
   pip install -r requirements.txt
   ```
3. Run tests before opening a pull request:
   ```bash
   python -m unittest discover -s tests -v
   ```
4. Never commit `.env`, SQLite `.db` files, or personal email credentials.
