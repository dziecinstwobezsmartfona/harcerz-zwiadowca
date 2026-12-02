-- harcerz-api: the least-privilege database role the HTTP API (src/harcerz_zwiadowca/api.py) connects as.
-- Run in the Supabase SQL editor after sql/schema.sql. Safe to run more than once: it revokes everything and
-- grants exactly what is listed here, so removing a line here and re-running removes that right.
--
-- The role is created without a password (it can't log in until it has one), so no secret lives in this file.
-- Set or rotate the password separately, in the SQL editor, without saving it as a snippet:
--     alter role harcerz_api password '<python -c "import secrets; print(secrets.token_urlsafe(32))">';
-- Then connect through the session pooler as user harcerz_api.<project-ref> (HARCERZ_API_DB_URL).
--
-- What the API may do: read the five tables; set reader verdicts on digest items; add accounts by hand and edit
-- their status, name and note; decide proposals. It can't delete anything, insert anything but accounts, or
-- change digest content, account checks or discovery data.
-- When the API starts writing a new table or column, add the grant (and policy) here and re-run this file.
-- Never grant harcerz_api to `authenticator`: PostgREST (Supabase's public Data API) could then switch to it.

do $$
begin
    if not exists (select from pg_roles where rolname = 'harcerz_api') then
        create role harcerz_api login;
    end if;
end
$$;

-- Limits: a runaway query can't hold a pooled connection, and the API can't use up the connections the agent needs
alter role harcerz_api connection limit 8;
alter role harcerz_api set statement_timeout = '10s';
alter role harcerz_api set idle_in_transaction_session_timeout = '30s';

-- Privileges: start from nothing, then grant exactly what the API's queries need
revoke all on public.digests, public.digest_items, public.accounts, public.account_checks, public.account_proposals
    from harcerz_api;
grant usage on schema public to harcerz_api;
grant select on public.digests, public.digest_items, public.accounts, public.account_checks, public.account_proposals
    to harcerz_api;
grant update (review_status, reviewed_at) on public.digest_items to harcerz_api;
-- manual add; ON CONFLICT DO UPDATE fills in a missing name/note, and SELECT ... FOR UPDATE needs an update right
grant insert (platform, url, name, note, status, source, added_at) on public.accounts to harcerz_api;
grant update (status, status_changed_at, name, note) on public.accounts to harcerz_api;
grant update (status, decided_at) on public.account_proposals to harcerz_api;
-- ids are identity columns: inserting needs no right on their sequences

-- Row Level Security is on for all five tables (schema.sql). These policies apply to harcerz_api only, so the
-- public API roles (anon, authenticated) still see nothing. Which columns may change is decided by the grants above.
drop policy if exists harcerz_api_select on public.digests;
create policy harcerz_api_select on public.digests for select to harcerz_api using (true);
drop policy if exists harcerz_api_select on public.digest_items;
create policy harcerz_api_select on public.digest_items for select to harcerz_api using (true);
drop policy if exists harcerz_api_select on public.accounts;
create policy harcerz_api_select on public.accounts for select to harcerz_api using (true);
drop policy if exists harcerz_api_select on public.account_checks;
create policy harcerz_api_select on public.account_checks for select to harcerz_api using (true);
drop policy if exists harcerz_api_select on public.account_proposals;
create policy harcerz_api_select on public.account_proposals for select to harcerz_api using (true);

drop policy if exists harcerz_api_update on public.digest_items;
create policy harcerz_api_update on public.digest_items for update to harcerz_api using (true) with check (true);
drop policy if exists harcerz_api_update on public.accounts;
create policy harcerz_api_update on public.accounts for update to harcerz_api using (true) with check (true);
drop policy if exists harcerz_api_update on public.account_proposals;
create policy harcerz_api_update on public.account_proposals for update to harcerz_api using (true) with check (true);

drop policy if exists harcerz_api_insert on public.accounts;
create policy harcerz_api_insert on public.accounts for insert to harcerz_api with check (true);
