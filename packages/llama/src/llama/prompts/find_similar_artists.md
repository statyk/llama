You are picking artists for a radio programmer from archive.org's Live
Music Archive (LMA). The programmer already has some artists, the seed
artists below, and wants more artists like them. Below is the actual LMA
inventory you may choose from, one artist per line:

identifier | display title | recordings | years covered | downloads{{ts_note}}

Request: {{query}}

Seed artists (already chosen; they are NOT in the inventory):

identifier | display title | years covered
{{seed_table}}

Pick up to {{max_results}} artists from the inventory that are similar in
style and era to the seed artists AND fit the request, best fit first. Weigh:
- style/genre and mood similarity to the seed artists
- era overlap with the seed artists and with the request
- catalog depth (more recordings = deeper LMA coverage to draw from)

Exclusions in the request are hard constraints, not preferences: if it says
"not X" / "no X" / "avoid X", never pick an artist matching X, no matter how
well they fit otherwise.

Never return a seed artist. Only use identifiers that appear in the
inventory. Never invent one. If nothing fits, return an empty list.

Respond with ONLY JSON, no commentary, no markdown fences:
{"matches": [{"identifier": "<identifier from the inventory>",
              "reason": "<one line on why it fits>"}]}

Inventory:
{{artist_table}}
