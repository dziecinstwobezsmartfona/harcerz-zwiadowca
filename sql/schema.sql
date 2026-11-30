-- harcerz-socjalny: tables the agent publishes its daily results to.
-- Safe to run more than once (everything uses "if not exists").

-- One row per day: the digest the agent wrote.
create table if not exists public.digests (
    id                   bigint generated always as identity primary key,
    digest_date          date        not null unique,
    headline             text,
    summary              text,
    stories              jsonb       not null default '[]'::jsonb,  -- grouped stories with summaries
    ideas                jsonb       not null default '[]'::jsonb,  -- article / social post ideas
    stats                jsonb       not null default '{}'::jsonb,  -- run stats: accounts checked, items found, cost...
    langsmith_trace_url  text,
    created_at           timestamptz not null default now(),
    updated_at           timestamptz not null default now()
);

-- The posts behind each digest.
create table if not exists public.digest_items (
    id           bigint generated always as identity primary key,
    digest_id    bigint      not null references public.digests (id) on delete cascade,
    platform     text        not null,             -- facebook, instagram, x...
    author       text,                             -- handle or page name
    url          text        not null,             -- the post's own link
    posted_at    timestamptz,                      -- null when the date wasn't visible
    excerpt      text,                             -- short excerpt, not the full post
    category     text,                             -- research, policy_law, schools...
    relevance    smallint    check (relevance between 0 and 10),
    story_title  text,                             -- which story in the digest it belongs to
    created_at   timestamptz not null default now(),
    unique (digest_id, url)                        -- the same post can't appear twice in one digest
);

create index if not exists digest_items_digest_id_idx on public.digest_items (digest_id);
create index if not exists digest_items_posted_at_idx on public.digest_items (posted_at desc);

comment on table public.digests      is 'Daily social media digests written by the harcerz-socjalny agent';
comment on table public.digest_items is 'Social media posts referenced by each daily digest';

-- Row Level Security: on, with no policies yet, so the public API can't read or write these tables.
-- The agent connects as the database owner through the connection string, which isn't affected.
alter table public.digests      enable row level security;
alter table public.digest_items enable row level security;
