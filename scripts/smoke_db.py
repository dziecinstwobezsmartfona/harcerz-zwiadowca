"""This script tests the connection to Postgres database hosted on Supabase"""

import os

import psycopg
from dotenv import load_dotenv

load_dotenv()
SUPABASE_DB_URL = os.getenv("SUPABASE_DB_URL")

with psycopg.connect(SUPABASE_DB_URL) as pg:
    with pg.cursor() as c:
        c.execute("SELECT count(*) FROM digests")
        print(c.fetchone()[0])
