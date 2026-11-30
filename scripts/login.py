"""This script tests if playwright can open and operate the local browser"""

import os

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

load_dotenv()
BROWSER_PATH = os.getenv("BROWSER_PATH")
HARCERZ_PROFILE_DIR = os.getenv("HARCERZ_PROFILE_DIR")

with sync_playwright() as p:
    browser = p.chromium.launch_persistent_context(
        user_data_dir=HARCERZ_PROFILE_DIR,
        executable_path=BROWSER_PATH,
        headless=False
    )
    page = browser.new_page()
    page.goto("https://www.facebook.com/login/")
    input("Log in, then press Enter..")    
    browser.close()
