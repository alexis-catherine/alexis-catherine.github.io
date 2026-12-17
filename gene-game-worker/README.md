# Gene game leaderboard (Cloudflare Worker)

A small API that stores gene game scores in a free Cloudflare D1 database.
The game page (`gene-game.qmd`) works without it; it just shows "coming soon"
for the leaderboard until `data-endpoint` is filled in.

Everything here fits in Cloudflare's free plan (100,000 requests a day, 5 GB
of database). The free plan has no card on file, so if a limit is ever hit,
requests fail for the rest of the day instead of costing money.

## One-time setup (about 30 minutes)

You need Node.js installed (`node --version` should print v20 or newer).

1. Make a free account at https://dash.cloudflare.com/sign-up. Don't add a
   payment method or pick a paid plan.
2. In a terminal, from this folder:

   ```sh
   cd gene-game-worker
   npm install                 # installs wrangler, Cloudflare's command line tool
   npx wrangler login          # opens a browser to approve access
   npx wrangler d1 create gene-game
   ```

   The last command prints a `database_id`. Paste it into `wrangler.toml`
   in place of `PASTE-DATABASE-ID-HERE`.
3. Create the tables, then deploy:

   ```sh
   npx wrangler d1 execute gene-game --remote --file schema.sql
   npx wrangler deploy
   ```

   Deploy prints the worker's address, something like
   `https://gene-game.<your-subdomain>.workers.dev`. If it asks you to pick a
   workers.dev subdomain first, any name is fine.
4. Check it works: open `https://gene-game.<your-subdomain>.workers.dev/board`
   in a browser. You should see `{"ok":true,"games":0,...}`.
5. Put that address (without `/board`) in `gene-game.qmd`:
   `data-endpoint="https://gene-game.<your-subdomain>.workers.dev"`. Commit
   and push; the site rebuilds and the leaderboard switches on.

## Updating to endless mode (Dec 2026)

If you set this up before endless mode existed, run these once, from this
folder, right after merging the pull request that adds endless mode:

```sh
git pull                    # get the new worker code from master
npx wrangler d1 execute gene-game --remote --file migrations/0001_add_mode.sql
npx wrangler deploy
```

The second command adds a `mode` column to the scores table; the third
deploys the worker that knows about it. Until then, endless games save to
the one-minute board (or fail if they have more than 150 genes). (New setups don't need this:
`schema.sql` already has the column.)

## Updating to labs and more species (Dec 2026)

Run these once, from this folder, right after merging the pull request that
adds labs, zebrafish, fly and yeast genes:

```sh
git pull
npx wrangler d1 execute gene-game --remote --file migrations/0002_add_lab_kinds.sql
npx wrangler deploy
```

Until then, scores still save, but without the lab or species split, so do
it soon after merging.

The Utah lab list lives in two places: the menu in `gene-game.qmd` and
`UTAH_LABS` in `src/index.js` (used for the "All Utah Human Genetics labs"
view). Change both, then `npx wrangler deploy`.

## Looking after it

See every score:

```sh
npx wrangler d1 execute gene-game --remote --command "SELECT id, created, name, score FROM scores ORDER BY id DESC LIMIT 50"
```

Hide a junk entry (it stays in the database but leaves the board and the
everyone-enrichment within a minute):

```sh
npx wrangler d1 execute gene-game --remote --command "UPDATE scores SET hidden = 1 WHERE id = 123"
```

Or delete it for good: `DELETE FROM scores WHERE id = 123`.

After changing `src/index.js`, run `npx wrangler deploy` again.

## What it guards against

- Only pages on alexisgarretson.com (and localhost, for testing) can submit.
- Genes must be approved HGNC symbols, or mouse, zebrafish, fly or yeast symbols (checked against
  `gene-game/data/symbols.txt` on the site); duplicates and unknown symbols
  are dropped, and a game can't have more than 150 genes (2,000 in endless mode).
- Names: letters, numbers, spaces and `.'_-`, up to 24 characters (labs: up
  to 40), with a short block list for links and obvious slurs or swearing.
- At most 5 saves per visitor and 100 saves overall per 10 minutes. Visitors
  are told apart by a hash of their IP address; the IP itself isn't stored,
  and the hashes are deleted after a day.
- A hidden form field that people never see; bots that fill it in are
  rejected.

## Trying it locally

```sh
npx wrangler d1 execute gene-game --local --file schema.sql
npx wrangler dev
```

This runs the worker at http://localhost:8787 with a local copy of the
database.
