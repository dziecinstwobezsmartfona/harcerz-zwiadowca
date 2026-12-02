-- harcerz-zwiadowca: tables the agent publishes its daily results to.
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

-- The accounts the agent watches (the source of truth; the agent keeps a local copy).
create table if not exists public.accounts (
    id                 bigint generated always as identity primary key,
    platform           text        not null,
    url                text        not null,       -- normalized profile/page URL
    name               text,
    note               text,
    status             text        not null default 'active'
                       check (status in ('active', 'paused', 'candidate', 'screened_out', 'rejected', 'removed')),
                       -- active: read daily | paused: kept, not read | candidate: discovered, waiting for approval
                       -- screened_out: discovered, but its posts weren't relevant enough (checked again later)
                       -- rejected: candidate turned down by a human | removed: no longer watched
    source             text        not null default 'manual' check (source in ('seed', 'manual', 'discovered')),
    discovery          jsonb,                      -- how a discovered account was found and checked
    added_at           timestamptz not null default now(),
    status_changed_at  timestamptz not null default now(),
    unique (platform, url)
);

-- One row per account per daily run: was it readable, and how useful were its new posts.
create table if not exists public.account_checks (
    id              bigint generated always as identity primary key,
    account_id      bigint      not null references public.accounts (id) on delete cascade,
    checked_at      timestamptz not null,
    status          text        not null check (status in ('ok', 'blocked', 'error')),
    new_posts       integer     not null default 0,   -- posts not seen before
    relevant_posts  integer     not null default 0,   -- of those, at or above the relevance threshold
    digest_items    integer     not null default 0,   -- of those, published in the digest
    unique (account_id, checked_at)                   -- a digest sent twice from the outbox adds nothing
);
create index if not exists account_checks_checked_at_idx on public.account_checks (checked_at desc);

-- Which account each digest post came from, and the reader's verdict on it.
alter table public.digest_items add column if not exists account_id bigint
    references public.accounts (id) on delete set null;
alter table public.digest_items add column if not exists review_status text not null default 'pending'
    check (review_status in ('pending', 'selected', 'rejected'));
alter table public.digest_items add column if not exists reviewed_at timestamptz;
create index if not exists digest_items_account_id_idx on public.digest_items (account_id);

-- The agent's proposals to add (discovered) or remove accounts. Only a human decision changes an account.
create table if not exists public.account_proposals (
    id          bigint generated always as identity primary key,
    account_id  bigint      not null references public.accounts (id) on delete cascade,
    kind        text        not null check (kind in ('add', 'remove')),
    reason      text        not null,                 -- discovered | failing | inactive | no_relevant_posts | not_selected
    evidence    jsonb       not null default '{}'::jsonb,
    status      text        not null default 'pending' check (status in ('pending', 'accepted', 'dismissed')),
    created_at  timestamptz not null default now(),
    decided_at  timestamptz
);
create unique index if not exists account_proposals_one_pending_idx
    on public.account_proposals (account_id, kind) where status = 'pending';

comment on table public.digests           is 'Daily social media digests written by the harcerz-zwiadowca agent';
comment on table public.digest_items      is 'Social media posts referenced by each daily digest';
comment on table public.accounts          is 'Social media accounts watched by the harcerz-zwiadowca agent';
comment on table public.account_checks    is 'Per-account results of each daily run';
comment on table public.account_proposals is 'Accounts the agent proposes to add or remove, waiting for a human decision';

-- Row Level Security: on, with no policies yet, so the public API can't read or write these tables.
-- The agent connects as the database owner through the connection string, which isn't affected.
alter table public.digests           enable row level security;
alter table public.digest_items      enable row level security;
alter table public.accounts          enable row level security;
alter table public.account_checks    enable row level security;
alter table public.account_proposals enable row level security;
