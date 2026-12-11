"""Seed Phase 01 roles and initial administrator/supervisor/executive accounts."""

import asyncio

from scripts.seed_login_accounts import seed_login_accounts

if __name__ == "__main__":
    asyncio.run(seed_login_accounts())
