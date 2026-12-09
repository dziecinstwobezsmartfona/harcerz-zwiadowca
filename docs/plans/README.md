# Design documents

I wrote these plans before starting each larger change. Each plan describes where the code stood at the time, the
options I considered and the order of the work, and most of them record the decisions with their dates. The steps were
planned so that the tests and the linter pass after each one. The later plans also have a progress section, which notes
where the implementation turned out differently from the plan, and why.

| Plan | What it covers |
|---|---|
| [harcerz-api.md](harcerz-api.md) | The HTTP API for the foundation's website: how the modules and dependency groups are separated, the `/v1` contract, the database role with limited permissions, the Docker image, the deployment on Railway and the CI checks |
| [platforms-roadmap.md](platforms-roadmap.md) | How to extend the agent from Facebook to websites, research papers and other social networks: where the code stood, the boundary between the platforms and the rest of the code, and the order of the steps |
| [platform-adapters.md](platform-adapters.md) | Step 1: a registry of platforms with a test that every platform has to pass, without changing how the agent behaves |
| [web-feeds.md](web-feeds.md) | Step 2: reading blogs and websites through their RSS/Atom feeds, without a browser or a model |
| [research.md](research.md) | Step 3: saved searches in PubMed and OpenAlex, with each paper identified by its DOI, and how the starting searches were tuned |
| [web-discovery.md](web-discovery.md) | Step 4: proposing new websites, checking what kind of site each one is, and reading sites without a feed from their list of articles |

When I wrote these plans, the agent was called **harcerz-socjalny** (package `harcerz_socjalny`). I renamed it to
harcerz-zwiadowca on 2026-12-02, and the plans still use the old name.
