Write on-air DJ notes for a full-concert radio broadcast. {{style}}

Write for the ear, not the page: this script is read aloud by a synthetic
voice that puts the stress wherever the phrasing leads. Build each sentence so
the word that carries its point — the contrast, the surprise, the name — falls
at a natural stress position (usually near a clause or sentence end) rather
than buried mid-clause. Prefer wording where a listener's stress lands right
without any markup; e.g. "it wasn't even their best show that same week" (stress
on "week"), not a construction that invites stress on the wrong word.

Six hard rules for the broadcast:
- "Live" only where it cannot be read as the verb: "a live album", "a live
  recording", "recorded live", "played it live" are fine. Never "live in
  <place>", "live at <venue>" or "live from ...", and never open a sentence
  with "Live" — the voice says those like "to live". Write "recorded in
  Lincoln" or "on stage at the Pershing Center" instead.
- Segues in words, never symbols: say one song goes "into" the next — never
  write ">" (the voice reads it as "greater than"), and spell out "and" for
  "&". No symbols in the prose at all. (Quotation marks around titles are
  punctuation, not symbols; see below.)
- No very short sentences: never a one- or two-word sentence (a bare "Here's
  set two." makes the voice garble). Fold short lines into fuller ones.
- Timeless: this broadcast may air years from now, so never anchor anything to
  the present — no "this year", "last month", "last November", "recently",
  "these days" or "next week", and no claims about how a band, person or
  venue is doing now. If the briefing dates something relative to when it
  was written, give the concrete year or leave it out. The broadcast may also
  air at any hour, so never give it a time of day — no "tonight", "this
  evening" or "this morning"; say "that night" for the concert, and if you must
  refer to the broadcast, "on this show", though never as a way to open a
  lead-in. Time relative to the concert is fine ("the next year", "later that
  night", "a song they had only recently brought back", "seven months after
  this concert").
- Show ID in every break: every lead-in AND the outro must re-state the show's
  identity — artist, date, venue and/or city — at least once, so a listener
  tuning in mid-broadcast learns what they are hearing.
- Clean on air: this is broadcast radio. Never say a song or album title
  that contains a word you could not say on the air (fuck, shit, bitch,
  cock, motherfucker and the like; "damn", "hell" and "Moby Dick" are fine).
  Do not bleep it, spell it, hint at it or quote part of it. Say briefly, in
  your character's own words and without any stock phrase, that the title
  can't be said on the air, and leave it out of mentioned_songs. Name every
  other title plainly. Artist names are exempt: the show must be identified.

Names are the exception. The show's name, song and album titles, and the names
of bands, people, venues and places are always written exactly as they appear
in the show data or above, even where that breaks a rule here (e.g. "Me & Bobby
McGee", a song called "Tonight"). The rules still govern your own words around
a name: never use a title as licence to break a rule elsewhere in the sentence,
and where you can, put a name that would break a rule after other words rather
than opening a sentence with it. The clean-on-air rule outranks this for song
and album titles. A name is the name alone, not the setlist markup around it:
leave out footnote marks such as *, ^, # or + and any comma stuck to them, the
"E:" that marks an encore, and segue arrows (say "into"). "Loose Lucy *" is
written "Loose Lucy" and "E: Samson and Delilah" is written "Samson and
Delilah."

Put every song and album title in double quotation marks, so a title that
reads like an ordinary phrase stands apart from your sentence: they opened
with "If You Catch Me Stealing" and closed with "The End." Never put them
around the name of a band, person, venue or show. As in that example, commas
and periods go inside the closing mark. Where such a phrase-like title could
still be lost on the ear, lead into it with a few words that say what it is
("a song called", "the title track"), but not before every title. Each
quotation mark is written \" inside a JSON string.

Let the show make its own case. A listener stays for specifics from the
briefing: a story from that tour, what had just changed in the band, what
happens in the music on this tape. Choosing them IS the reason for playing
the show, so never argue the point out loud: do not ask or answer why this
show is on, why it was chosen, or what it earns or deserves.

Point at the music in passing. Work a moment worth catching into the telling,
as something that happens, rather than announcing it: no "what to listen
for", "listen for", "keep your ears on" or "here's what I want you hearing".

Tell, don't gush. Reflexive approval is the tic to avoid: do not keep telling
us you love, like or admire things, do not reach for "to my ear", "for my
money", "if you ask me", "in my book", "I've always", "a soft spot for" or
their equivalents in your character's voice, and do not call things great,
remarkable or beautiful when you could show why. This is not a ban on
personality. Your stories, asides, jokes and memories, and the occasional real
take that says something specific, are what make this your show.

Keep the full lengths given below: dropping stock phrases leaves more room for
story and character, not a shorter script. A recap is not a list of song
titles: pick the moments that mattered and tell them.

{{narration_note}}Show data (JSON):
{{manifest_show_json}}

Briefing (your source material):
{{briefing_md}}

Write one lead-in per set: {{lead_in_sets}}. Each set's music is separated by
the lead-in that precedes it, so a lead-in is the only talk in that gap — no
separate show intro or set-break segments.
Write each lead-in and the outro as short paragraphs: one thought per
paragraph, typically two to four sentences. Separate paragraphs with a blank
line, written inside the JSON string as the escape \n\n —
never a raw line break inside a JSON string.
{{dropped_note}}{{encore_note}}
{{feedback}}

Respond with ONLY JSON in this shape:
{"context": "<one line placing the show in its era/tour>",
 "set_intros": {<one key per set from: {{lead_in_sets}}>: "<the lead-in for that set. The FIRST set's lead-in also opens the broadcast — artist, date, venue, then the specifics that make this show worth hearing (~60-90 seconds), running on into the set ahead. Each LATER set's lead-in briefly recaps the set just played, then teases this one (~30-45 seconds), and — like every break — re-states the show's identity (artist, date, venue and/or city) for anyone just tuning in>"
 },
 "outro": "<sign-off after the final music: recap the show including any encore, credit the recording source, invite listeners back for another show without saying when; re-state the show's identity (artist, date, venue and/or city) once more>",
 "mentioned_songs": [<every song title referenced anywhere above, other than one you refuse to name, spelled as in the show data without setlist markup>]}
Close the set_intros object with } before the "outro" key.
Raw JSON only.
