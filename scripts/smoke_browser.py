"""This script tests if playwright can open and operate the local browser"""

import os

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

load_dotenv()
BROWSER_PATH = os.getenv("BROWSER_PATH")

with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=BROWSER_PATH, headless=False)
    page = browser.new_page()
    page.goto("https://example.com")
    print(page.title())
    print(page.aria_snapshot())
    browser.close()
