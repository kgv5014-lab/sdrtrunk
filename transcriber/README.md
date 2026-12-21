# SDRTrunk call transcriber

A small local service that turns SDRTrunk calls into text. SDRTrunk uploads each finished call to it
through its built-in **Rdio Scanner** streaming option, so SDRTrunk itself needs no changes. The service
saves the audio, transcribes it with Whisper, and logs every call with its time, talkgroup, radio ID and
transcript in a searchable page at <http://localhost:3000>.

```
SDRTrunk --(Rdio Scanner upload: MP3 + talkgroup, radio ID, time)--> transcriber --> Whisper
                                                                         |
                                                     call log (SQLite) <-+--> web page
```

Two Whisper integrations are included:

| Backend | What it is | When to use it |
| --- | --- | --- |
| `faster-whisper` (default) | Runs Whisper inside the service on an NVIDIA GPU (or CPU) | Best accuracy and speed on an NVIDIA card |
| `whisper-cpp` | Sends audio to a running [whisper.cpp](https://github.com/ggml-org/whisper.cpp) `whisper-server` | No Python GPU libraries, AMD/Intel GPUs via Vulkan, or Whisper on another PC |

## Install on Windows

You need Python 3.11 or newer (3.12 recommended, from [python.org](https://www.python.org/downloads/), tick
"Add python.exe to PATH") and a current NVIDIA driver.

1. Copy this `transcriber` folder anywhere, for example `C:\sdrtrunk-transcriber`.
2. Double-click **install.bat**. It creates a private Python environment in `.venv` and installs the
   service plus the NVIDIA cuBLAS and cuDNN libraries (about 1.5 GB download).
3. Nothing to set for the graphics card: start-transcriber.bat finds the GTX 1070 by name (through
   `nvidia-smi -L`) and gives Whisper only that card, leaving the 1070 Ti for Ollama. The window shows
   `Whisper uses the GTX 1070: GPU-...` when it works. For another card, set `WHISPER_GPU_NAME` at the
   top of use-whisper-gpu.bat. Don't rely on card numbers: Windows tools and CUDA can number the two
   cards differently, which once put Whisper on the same card as Ollama.
4. Optional: open **config.toml** in Notepad to change other settings.
5. Optional: put local unit names, streets and 10-codes in **vocabulary.txt**, one per line.
6. Double-click **start-transcriber.bat**. The first start downloads the `large-v3-turbo` model
   (about 1.6 GB) and then logs `faster-whisper model loaded`.
   If the transcriber is already running (from start-everything.bat, say), a second window only shows
   "The transcriber is already running (port 3000). This window can be closed." and does nothing else, so
   calls are never done twice. Another program using port 3000 gives the same message.

Check Whisper on its own with any recording before wiring up SDRTrunk:

```
.venv\Scripts\python.exe -m sdrtrunk_transcriber --test-file "C:\path\to\a\recording.mp3"
```

### GTX 10-series notes

* Keep `compute_type = "int8"` (or `"float32"`). GTX 10-series (Pascal) cards run float16 very slowly, and
  CTranslate2 only supports int8 on Pascal through its int8/float32 mode, which is what `int8` selects.
* The service uses CUDA 12 libraries. CUDA 13 no longer supports GTX 10-series cards, so don't upgrade
  those packages past what `requirements-gpu.txt` pins.
* faster-whisper, CTranslate2 and the NVIDIA libraries are pinned to the exact versions that work on these
  cards (faster-whisper 1.2.1, CTranslate2 4.8.3, cuBLAS 12.9.2.10, cuDNN 9.7.1.26), so an update never
  brings in a newer one by itself. To try newer ones, change the pins together and test Whisper on this PC.
* Whisper (about 1.5 GB with int8) shares the 1070 with the monitor and Windows' own windows. Ollama's
  model (about 6 GB) gets the 1070 Ti to itself: on the monitor's card it no longer fit once a few programs
  were open, and part of it ran on the CPU.
* SDRTrunk does not use the GPU, so decoding is not affected.

## Updating SDRTrunk and the transcriber

Double-click **update-sdrtrunk-plus.bat** in the sdrtrunk code folder (on this PC
`E:\SDR-Stuff\FreshSDRTrunk\BUILD\sdrtrunk`). Windows asks whether to let it make changes: click Yes, and the update
carries on in a new admin window (admin rights are needed to pause the background start-up). It waits until SDRTrunk and the transcriber are closed (type C
to have it close them), gets the code, builds SDRTrunk and copies the new transcriber
files into `E:\SDR-Stuff\sdrtrunk-transcriber`. It never touches config.toml, vocabulary.txt, codes.csv,
corrections.csv, places.csv, places-geo.json, address-ranges.json, paging_tones.csv or the data, ab-samples and blank-samples folders.
The code is the git repository in the code folder, which is where changes are made and committed. Commits made
on this PC are kept (it says how many are not on GitHub yet). New commits on GitHub are taken only when this PC
has none of its own; when both have new commits it stops and changes nothing (the coordinator session merges
them first). Without internet it says GitHub could not be reached and builds the code already on this PC. Files
edited on this PC and not committed stop the update.
It remembers which version it last built and installed, in `update-installed-commit.txt` next to the code folder
(written only when the build and the copy both worked). If the code is still that version, it says Already up to
date and asks whether to build again anyway. Otherwise it lists the changes since then and builds without asking,
which also covers changes made on this PC that were never sent to GitHub. When there is no record yet (the first
update after this was added), it says so and builds. Python packages are updated when `requirements.txt` or
`requirements-gpu.txt` in the new code differ from the ones in the transcriber folder. If that package update
fails, `update-packages-pending.txt` next to the code folder stays until it works, and the next update tries again
(even when it finds the code up to date).
If the build fails, the old SDRTrunk is put back and the build log is in `update-log.txt` next to the code
folder. The previous SDRTrunk stays in `sdrtrunk-previous-image` until the next update. For a different
transcriber folder, run `update-sdrtrunk-plus.bat -TranscriberDir "D:\my-transcriber"`.
At the end (also when it stops after closing the programs, or finds nothing to do) it starts everything again once, the way the tray icon's
**Open the windows when I'm signed in** says: ticked, with windows (start-everything.bat); unticked, with no
windows (the boot task). If the windows do not come up within 15 seconds, it starts the boot task instead and
says so in yellow; after an install the new tray icon then opens the windows (otherwise use **Start with windows**
in its menu). Without boot-on.bat it starts nothing; start things with
your usual batch file. Either
way the update ends with the tray icon (the dot by the clock) running, as you, not as admin. If it is not there,
the updater says so in yellow: double-click **start-tray.bat** in the transcriber folder.

## Point SDRTrunk at it

1. In SDRTrunk open **Playlist Editor > Streaming**, add a **Rdio Scanner** stream and set:
   * **Name**: `Transcriber`
   * **API Key**: any text, for example `local`. If you also put it in `api_key` in config.toml, the
     service rejects uploads without it.
   * **System ID**: any number above 0, for example `1`
   * **RdioScanner URL**: `http://localhost:3000` (SDRTrunk adds `/api/call-upload` itself)
   * **Enabled**: on
2. Save. Within a few seconds the stream status turns **Connected**.
3. In **Playlist Editor > Aliases**, open each talkgroup you want transcribed, and under **Streaming**
   tick **Transcriber**. SDRTrunk only uploads calls whose alias is assigned to a stream.
4. Recommended: in **User Preferences > Audio > Call Management**, turn on duplicate call detection and
   **Streaming** suppression, so the same call heard on two sites is transcribed once.

Calls appear on <http://localhost:3000> a moment after they end. The page refreshes every five seconds,
searches transcripts, and filters by talkgroup or radio ID.

No call is lost between SDRTrunk and the transcriber when a connection closes at the wrong moment. The web server
keeps an idle connection open 75 seconds, longer than SDRTrunk keeps it (30 seconds), so SDRTrunk always closes it
first. (Before, the server closed it after 5 seconds, and a call sent just then was lost: 30 to 70 a day, shown in
SDRTrunk's log as `header parser received no bytes`.) And SDRTrunk sends a call once more on a new connection if
a connection still drops before the transcriber answers; if the first copy did arrive, the transcriber answers
the second as imported and logs the call only once (`transcriber.log`: `Call N came again from SDRTrunk (TG ...);
kept the first copy`). The web server no longer prints a line for every request in its window.

The pages refresh only while you can see them. In a browser tab in the background, on a locked phone, or
behind another tab of the app, the call log, map, aviation, units and history pages stop asking for new
calls, and catch up once as soon as they are shown again. Sound keeps playing: a call you started, and the
Listen stream (with the call it is playing on the lock screen), go on while the page is hidden.

When nothing new has come in, a page that asks again gets the answer it had last time straight away, so open
pages and phones no longer keep the call log busy. Anything new (a call, a fix, a change on the map, an
edited codes.csv or places.csv) is in the next refresh, as before.

## Using whisper.cpp instead

1. Download a Windows release of whisper.cpp (the CUDA or Vulkan build) and a model such as
   `ggml-large-v3-turbo.bin` or `ggml-medium.en.bin`.
2. Start it: `whisper-server.exe -m ggml-large-v3-turbo.bin --port 8080`
3. In config.toml set `backend = "whisper-cpp"`. The default `url` matches the command above.

## Where things are stored

* `data\calls.db`: the call log (SQLite, with full-text search on transcripts). It is saved in a faster
  way that is safe if the transcriber crashes; only a Windows crash or power cut can lose the last few
  seconds of saves (the file itself stays intact).
* `data\calls\YYYY\MM\DD\`: one MP3 per call
* Tone-out pages from SDRTrunk's two-tone paging decoder are kept in the same `calls.db`

Old call audio is deleted after 7 days, and the oldest goes first if all of it passes 1 GB (`[recordings]`
in config.toml). Audio of calls on an incident or that sent a phone alert is kept. The call and its
transcript stay in the log, and the player says "audio deleted".

Deleting the `data` folder starts a fresh log. Calls that were still waiting when the service stopped
are transcribed when it starts again.

## Local codes, call signs and times

`codes.csv` (copied from `codes.example.csv` on first start) holds your area's radio codes. The starter list
is for Northampton County, PA: Pennsylvania State Police 10-codes and the county's call-sign numbering,
where the first two digits are the station and the last two the unit type (2081 = Easton, ambulance).
Codes vary by agency, so check the list against what you hear and edit it in Excel or Notepad. Changes
apply without a restart, and labels update on calls already in the log.

| Column | What it does |
| --- | --- |
| `type` | `ten-code`, `signal`, `station` (two-digit station number), `unit-suffix` (last two digits, e.g. `81-89`), `police-esn` (two-digit police department number), `call-type` or `acronym` |
| `code` | `10-23`, `Signal 33`, `20`, `81-89`, `ALS` (call types and acronyms match as written, capitals included) |
| `meaning` | Shown as a label under the transcript |
| `applies_to` | `all`, `police`, `fire`, `ems`, `fire-ems`. When a code means different things to different agencies, the talkgroup name picks the row |
| `prompt` | `yes` adds the code to Whisper's hint list. Keep this to the 10 or so codes you hear most |

What happens to each call:

1. Codes marked `prompt` are sent to Whisper as hints, before your `vocabulary.txt` terms. When the hint
   list is full they get about 60 characters (8 or so codes), the ones lowest in the file first; see
   "How the hint list is shared".
2. Spoken codes in the list are rewritten: "ten four" or "10 4" becomes `10-4`, "signal thirty three"
   becomes `Signal 33`. Bare four-digit numbers like `1023` are left alone, because they are usually
   call signs.
3. A four-digit 24-hour time within `time_window_minutes` (default 3) of the call, like "1346" said at
   1:46 PM, becomes `13:46`. Numbers after unit words ("Engine 1346"), house numbers ("1346 Main St",
   "1346, Blue Mountain Drive", or the same number said with a street elsewhere in the call) and units
   calling or being called by County ("1346 County", "County, 1346, on scene") are left alone. Whisper writes the time dispatch reads at the end of a call many
   ways ("14-16", "14, 11", "13.43 hours", "Ops 113-30"); these become `14:16` and so on too.
4. The call log page shows labels such as `10-23 Arrived on scene`, `2081 Easton Fire/EMS, Ambulance`,
   `EMS 15 Hanover Twp Fire/EMS`, `ALS Advanced life support call` and `13:46 1:46 PM`. Call signs
   written with a dash (`15-82`) count too. On police talkgroups, three- and four-digit numbers are read
   as police cars instead (`2741 Palmer Twp PD, car 41`). Whisper's original text is kept in the log as `transcript_raw`.
5. Numbers that are not units get no unit label: house numbers (a street follows, with or without
   "Street" for streets in `places.csv`: "1360 Butler"), apartments and rooms ("Apartment 505"), years
   ("a 2016 Jeep", "March of 2027") and 911 calls ("a 911 hang-up"). The unit board skips them too.
   Times Whisper already wrote with AM or PM keep it ("11:16 PM").

## Local streets and landmarks

`places.csv` helps Whisper with street names. It starts with a short hand-made list (`places.example.csv`).
Run **fetch-places.bat** once to replace it with every named road (including private drives in
complexes and plazas), numbered route, highway exit, named bridge and landmark in the map's area
(`[map] area` in `config.toml`: Allentown to Easton and north through the Slate Belt to Blue Mountain)
from OpenStreetMap. If the transcriber is running, it then places every call on the map again. Landmarks include hospitals, schools, colleges, fire and police stations,
malls, shopping centers, supermarkets and big stores, gas stations and convenience stores, restaurants,
banks, pharmacies, apartment and townhouse complexes, neighborhoods, industrial and business parks,
churches, cemeteries, parks, golf courses, stadiums, hotels and train stations. It takes a minute or two, and running it again later refreshes the list. If a download
gets cut off it is retried, then other public OpenStreetMap servers are tried. Downloads that worked are
kept for a day in `data\osm-cache`, so running it again after a failure only fetches what's missing.

| Column | What it does |
| --- | --- |
| `name` | How the place is written, e.g. `Northampton Street`, `Route 22`, `I-78` |
| `kind` | `street`, `route` or `landmark` |
| `municipality` | Town or township. A street in two towns has a row for each |
| `spoken` | Other ways it is said, separated by `\|`, e.g. `the Circle` for Centre Square |
| `prompt` | `yes` makes it a candidate for Whisper's hint list |
| `rank` | Bigger is more important (road size and length). Picks hints when there are too many |
| `osm_id`, `source` | Where the row came from. Rows you add with any `source` other than `osm` survive a re-fetch |

What happens to each call:

1. Whisper only reads about 200 words of hints, so each call gets the biggest roads and landmarks of the
   town in its talkgroup name ("Easton PD" gets Easton's streets), then the biggest roads overall. For
   talkgroups without a town in the name, list the towns under `[places.areas]` in `config.toml`.
2. Spoken street numbers and routes are written the way dispatch writes them: "twenty second street"
   becomes `22nd Street`, "route two forty eight" becomes `Route 248`, "interstate seventy eight"
   becomes `I-78`, "exit fifty one b" becomes `Exit 51B` (exits in the list only). "En route twenty
   minutes" is left alone.
3. Near-miss spellings right before a street word are fixed against the list: "Northamton Street"
   becomes `Northampton Street`. Short names (under five letters) and names already in the list are
   left alone, and a street in the talkgroup's own town wins a tie.

The script also writes `places-geo.json` (road lines, landmark points, town outlines) for the incident
map, then downloads house-number ranges for Northampton and Lehigh counties from the US Census and
writes `address-ranges.json` (see below). If the Census site is down, the street list is still updated and
`fetch-places.bat --addresses-only` fetches just the house numbers later.

### Misheard addresses

With `address-ranges.json` in place, every house address in a transcript is checked against the real
house numbers on that street ("Ferry Street, Easton: 600 to 999"). When Whisper gets one slightly wrong:

1. A number that exists somewhere on the street, or is within a few numbers of one, is left alone.
2. Otherwise the usual Whisper slips are tried: "sixteen" for "sixty", an extra or missing digit, two
   digits swapped. Then a similar-sounding street in the area that does have the number.
3. The address is fixed only when exactly one answer fits best. A tie is settled by an incident already
   on the map nearby; otherwise nothing changes.
4. A street that isn't in the list at all is matched by sound against every local street (smart address
   lookup, soundalike.py): "Grimminsburg Avenue" is Freemansburg Avenue, "Shanersville, Railroad" is
   Schoenersville Road, "Orvieto Corrie" is Orvieto Court. A sound-alike is only used when what else
   dispatch said agrees: the house number is on that street, the cross street ("Cross of Westgate
   Drive") meets it, or the town ("Hanover Township Communications") is right. The closer it sounds,
   the less has to agree, and it has to beat every other street clearly.

The call log shows "address fixed, heard as ..." on fixed calls, and Whisper's own words stay in
`transcript_raw`. The map also uses the ranges to put a house address on the right part of its street
without the online lookup. To see what it would change on calls you already have, run
**check-addresses.bat** (last 30 days; `check-addresses.bat 90` for more); it changes nothing. Turn it off
with `fix_addresses = false` under `[places]`.

## Who is talking

Each call is marked **Dispatch** or with the unit that is talking ("1781", "Medic 27", or just "Unit")
on the call log, the map, the Transcripts tab in SDRTrunk and in the summaries. Hover over it to see
whether it came from the radio ID or was worked out from the words. The "Radio ID, unit or Dispatch"
box on the call log finds calls by it.

SDRTrunk only gets a radio ID for some talkers (on many talkgroups it sends 0), so the label comes from:

- **The radio ID**, when there is one: it's a unit. The first time a radio says its call sign
  ("1781 County, I'm clear") the transcriber remembers it, and that radio's later calls show 1781.
- **How the call is worded.** On police talkgroups a unit says its number first ("1770 County") and the
  dispatcher says County first ("County 1784 for your status"). On fire and EMS talkgroups it's the
  other way around ("County, 2851, responding" is the unit). "2851 from 2857" is 2857 anywhere.
  Addresses read twice, "year-old", "respond to", ALS/BLS and "show you on scene" sound like dispatch;
  "I'm", "we're" and "show me" sound like a unit.

Calls with nothing to go on are left unmarked rather than guessed. The incident map no longer takes a
unit reading back its orders as a new dispatch, and a unit talking without saying its number joins the
incident it is on. The unit board gives "on scene" to the unit that said it, not every unit named.
Settings are under `[speakers]` in config.toml.

## One app with tabs

Open `/app` (for example `http://localhost:3000/app`, or your Tailscale address followed by `/app`) for
everything in one place: Map, Calls, Listen, Aviation, History and Summaries as tabs, in a dark look.
A Settings tab shows up once a settings page exists. Tabs stay open in the background, so live audio
keeps playing while you look at the map; the tabs you are not looking at don't refresh until you open them
again. On an iPhone, open it in Safari, tap Share, then
**Add to Home Screen**; it then opens full screen with its own icon. The friends' link opens the same
app with only Map, Calls and Listen. The old addresses (`/map`, `/listen` and so on) still work.

## Incident map

<http://localhost:3000/map> shows possible incidents on a street map, built from the transcripts. It
updates itself every 10 seconds. Click a dot for the address, the time, the tone-outs just before it, the
10-codes heard, and the calls with play buttons; the words that set the type ("MVA", "structure fire") are
highlighted. Colors: red fire, green EMS, blue police, orange MVA (motor vehicle accident: "MVA",
"M.V.A.", "MVC", "rollover", ...), gray unknown. The type comes from the talkgroup name, then words in the
calls, then a tone-out just before.

* **Time and type filters**: last hour, 6 hours, today, 24 hours, this week (since Sunday) or 30 days, and
  tick boxes for Fire, EMS, Police, MVA and Other. Both are remembered by the browser.
* **Dashboard layout**: incidents on the left, the map in the middle, and **Live calls** on the right. Live
  calls shows the newest transcripts and tone-outs as they come in, with Play, **Edit** (the same as on the
  call log: replaced words are fixed in later calls too) and **Show on map** for calls in an incident. Calls
  in map popups have Edit too. On a phone or narrow window the three parts are tabs.
* Popups never get taller than the map; long incidents scroll inside, so the close button stays in view.
* **New incidents** pulse and have a NEW badge; the browser tab shows how many, e.g. "(2) Incident map".
  Opening one, or **Mark all seen**, clears it.
* SDRTrunk's **Transcripts** tab has the same list under **Incidents**, with the same filters and an
  **Open Map** button.

It needs the street list: run **fetch-places.bat** once (see above). Calls logged before that are mapped
as soon as the list exists.

Long catch-up jobs show how far along they are: placing every call on the map again (after
fetch-places.bat, which waits with a bar until it's done), Ollama summaries after a restart, and calls
that waited while the transcriber was closed. The transcriber window prints a line like
`Placing calls on the map  [##########--------------] 4,210 / 9,800  42%  about 6 min left` every
30 seconds, and the map page shows the same as a note with a bar at the top of the incident list
(`/api/progress`). The updater numbers its steps and shows a clock and a bar during the build, based on
how long the last build took.

What happens to each transcribed call:

1. **Find a place.** The transcript is checked against the street list for a house address
   ("1234 Northampton Street", "the 1200 block of Northampton St"), an intersection ("North 3rd and
   Northampton", "Route 22 at Freemansburg Ave", "Main Street between 3rd and 4th") or a landmark
   ("Easton Hospital"). Unit numbers aren't house numbers ("Engine 4 Route 22", "Medic 2081 Main St").
   "In Nazareth", "Palmer Township" or a town in the talkgroup name picks the town when a street name
   exists in several. When nothing names the town, these clues pick it, in this order:
   * a **cross street** that is in only one of those towns ("120 Main Street, cross of Broad Street");
   * the **units sent**: a call sign's station number, looked up in the `station` rows of `codes.csv`
     ("Engine 5011" is station 50, "Nazareth Fire/EMS", so Nazareth). A bare "5011" counts too, but not a
     house number ("5011 Main Street"). On a police talkgroup, police cars go by their `police-esn` row.
     A station whose name has no town on the map, or a regional one ("Northampton Regional EMS"), says
     nothing;
   * a **tone-out** just before a fire or EMS call ("Fire 10" is station 10's town); never for a police
     call;
   * the same clues in the **calls just before** on the same talkgroup (the rest of the dispatch), or a
     **mile marker** named there close to one of the towns. These are used only when the call's own units
     and tone-out don't pick a town. Looking back stops at an earlier call that names another place (that
     was a dispatch before this one), and skips a call already on an incident elsewhere;
   * last, an **incident on the map** in the last 45 minutes on that street in one of the towns.

   A clue only counts for a town the street is in, and two clues for two of its towns settle nothing.
   The popup says how the town was chosen, under the address, for example "Town from Engine 5011",
   "Town from cross street Broad Street", "Guessed Nazareth; Main Street is also in Bethlehem" (placed
   by the online search without a town) or "Main Street is in Bethlehem, Nazareth; town not known".
   Streets in only one town are found exactly as before, and nothing is shown for them.
2. **Put it on the map.** Intersections and landmarks are placed offline from `places-geo.json`. House
   addresses are looked up with OpenStreetMap's free search, at most one a second, and every answer is
   saved in `calls.db` so nothing is looked up twice. Answers that aren't on the named street are
   ignored. With `online_lookup = false`, an address on a short street (under 2 km) is placed at the
   middle of the street and marked approximate; others are skipped.
3. **Group into incidents.** Calls naming places within 500 m of each other within 45 minutes are one
   incident. A house address heard later moves the dot from the intersection to the house.
4. **Follow-up calls.** A call that names no place but names a unit ("Engine 2011 on scene", "2081 on
   location") joins the most recent incident in the last 45 minutes that the same unit was in. A radio's
   talker alias (e.g. `ENGINE 41`) counts too. Four-digit call signs match with or without the unit word.
5. **Tac channels.** A tone-out usually ends with the channel ("Lower Saucon Communications, on TAC 2,
   16:32"), and the popup shows it ("Working on Tac 2"). Calls on that Tac talkgroup then join the
   incident for up to an hour after its latest call, even with no place in them. Whisper's "Tag 2",
   "Pac-1" and "TAC 3-634" count. The latest incident sent to a channel gets its calls. Ops channels are
   shown but not followed, since they carry many incidents at once (`follow_channels` under `[map]`).
   When every unit is done ("all the units are available") the channel is free again.
6. **Other calls with no place** join an incident when they name its street within 15 minutes ("staging
   on Northampton Street"). A unit that went available, or was sent to another call ("1786, you are
   responding..."), stops following its earlier incident. A new dispatch never joins by these rules; one
   more than 100 m away, or to the same place more than 20 minutes after the last call, starts a new
   incident. The call type comes from the dispatch first, so a later call mentioning a crash doesn't turn
   a fire alarm into an MVA.
7. **Police, fire and EMS sent to one scene.** Each dispatcher words the place a little differently, so a
   dispatch that brings a service the incident doesn't have yet (police to a fire, an ambulance to a
   fight) joins it within 15 minutes of its latest call: within 500 m, anywhere along the same street
   (up to 2 km), or, if its place couldn't be found, when it names the incident's street. The call types
   must go together: a theft and a cardiac arrest a block apart stay two incidents. The service comes
   from the talkgroup, or on a shared "Fire / EMS" talkgroup from the call (an ambulance or ALS/BLS is
   EMS, an engine is fire). The map shows Police / Fire / EMS tags on each incident, and "Several
   services" shows only incidents more than one service was sent to.
8. **Made-up transcripts are skipped.** On unclear audio Whisper often reads its hint words back
   ("Dispatch, Engine 12, Main Street") or repeats a phrase over and over. Those calls stay off the map.

Radio speech is messy, so some calls are missed and some land in the wrong place. Each call in a popup
shows its transcript and how it was placed (house address, intersection, landmark, or street only), and
**Remove from map** hides a wrong one ("Show removed" brings it back).

**Play all.** An incident with more than one call has a **Play all** button at the top of its popup. It
plays every call in time order with a one second pause between them, highlights the call playing and
scrolls to it, and has Back, Next and a speed choice (1x to 2x). The PC joins the calls into one MP3
(kept in `data\incident-audio`, the newest 40), so an iPhone keeps playing with the screen locked, and
the lock screen's skip buttons go to the next or previous call. Calls whose audio was deleted are
skipped, and the popup says how many. The friends' map has it too.

**Fixing it by hand.** Under each call in a popup: **Move to…** puts it in another incident nearby in
time, **Own incident** takes it out into an incident of its own, and **Not an incident** takes it off the
map. **Merge into…** at the bottom joins two incidents. Fixes are kept when the map is rebuilt.

After editing `places.csv` by hand, map earlier calls again with (from the same PC):
`curl -X POST http://localhost:3000/api/map/rebuild`

**What a rebuild does.** A rebuild (after `fetch-places.bat`, the command above, or an update that changes
how calls are placed) places only the calls of the last 30 days again; older incidents stay on the map and in
History just as they were. Older calls that were never placed (for example after an earlier full rebuild was cut
short) are placed too, but only after the recent ones, and `fetch-places.bat` doesn't wait for them. It all runs
in the background and goes easy on the PC: after each call it rests about as long as that call took, and longer
while Whisper has calls waiting, while new calls are still placed right away (one that came in before its
incident was placed again is looked at once more at the end). Asking for a rebuild while one is running lets
that one carry on, unless the street list changed since it began. To change how far back it goes, set `rebuild_days` under `[map]` in `config.toml` (`0` = every call,
which can take many hours on a big call log).

Settings are under `[map]` in `config.toml`. The map page loads Leaflet and the map tiles from the
internet; map data is © OpenStreetMap contributors.

### Dispatches with no address

When a dispatch goes out with no address heard, or one that can't be found on the street list, it can't
go on the map by itself. **📍 Needs an address** on the map page lists those dispatches from the last 24 hours
(or 7 days), with a count on the button. Each one shows the talkgroup, any tone-outs just before it, the
words, and a player. Type the address and pick one of the suggestions from the street list (a house number
typed first is kept), then press **Put on map**. It becomes an incident, shows in History and on the heat
map, and stays put if the map is rebuilt. Calls the map couldn't place in the 45 minutes after it are looked
at again, so a unit's "on scene" joins it. **Not an incident** takes a call off the list. Friends on the
share link don't see the list.

### Incident history and heat map

<http://localhost:3000/history> (the **History** link on the map) shows every incident placed so far as a
heat map: busy places glow warmer, and zoomed in close each incident is a dot you can click to read its
calls. Filter by type (Fire, EMS, Police, MVA, Other), by what happened (structure fire, fall, ...) and by
dates (all history, the last 7/30/90 days, 12 months, or picked dates). The side panel lists the ten
busiest addresses or streets, a day-of-week by hour-of-day grid (click a square to show only that hour),
and counts by type. **Download CSV** saves what is shown as a spreadsheet file.

The history is kept in its own table in `calls.db` (`incident_history`). Rebuilding the map clears and
refills the recent incidents, but not the history: rows are matched by each incident's first call, so a rebuild
updates them instead of adding them twice. A row only goes away when its calls are joined into another
incident, or its first call is taken off the map by hand. Removed incidents show with **Show removed**.

The history is brought up to date every minute, looking only at the incidents that changed since then, and
at every incident once an hour. If a call was ever put in two incidents, the one with more calls stands for
it in the history (the older one if both have as many calls), and that row is not written again each minute.

### Helicopters from ADS-B

If an ADS-B receiver (readsb, tar1090 or ultrafeeder) runs on your network, the map can show helicopters
with a short trail, and mark one coming down low near a recent incident as landing there ("🚁 LIFE12
landing" on the incident).

Each helicopter is remembered by its ADS-B code and sorted into medevac (red), police (blue) or other
(gray):

- by its registered owner when the receiver knows it (Geisinger Life Flight, Air Methods, PHI, state police);
- else learned from where it sets down: two landings at a hospital, or one at a hospital and one at an
  incident, make it medevac. Hospitals come from `places-geo.json` (fetch-places.bat), plus any you add
  under `[aircraft] hospitals`;
- or by hand: its popup on the map has Medevac, Police, Not medevac and Let it learn buttons.

Phone alerts go out only for medevac landings near an incident (`alert_only_medevac = false` alerts for
any helicopter). The incident keeps a note such as "🚁 Medevac N812LF landed 2:14 PM" after the
helicopter leaves, on the map and in SDRTrunk's Incidents tab. In `config.toml`:

```toml
[aircraft]
enabled = true
url = "http://192.168.50.102:8080/data/aircraft.json"
# Name aircraft you know, or show only these with all_helicopters = false
watch = [{match = "N123AB", name = "St. Luke's 1"}]
# Also send a phone alert when a helicopter lands near an incident
alert_landing = true
```

The service reads the receiver, so the map works the same from your phone over Tailscale.

### Highway mile markers

Calls given by mile marker are pinned at that marker, on the side of the highway the call names:
"337.5 Route 22 East", "78 westbound, mile marker 72.4", "33 southbound, 5.8". Whisper's slips are
read too: "3-3-4-1, Route 22" is 334.1 and "Route 27.4, 22" is 327.4. "Starting mileage" on transports
is ignored. This covers US 22, PA 33, I-78 and the Turnpike's Northeast Extension (I-476) inside the
map's area (PA 33 up to the Monroe County line), with nothing to download: the markers are measured along the
highways in places-geo.json from each interchange's mile number (I-78 from PennDOT's own marker points).

Zoomed in, the map labels every mile ("22 · 334"). Turn the labels off with **🛣️ Mile markers** in the
layer list at the top right.

### PennDOT traffic and cameras

The map can show PennDOT's crashes, road closures and roadwork from the public 511PA website (no sign-up),
and the traffic cameras in the map area. Click a camera for its picture, refreshed every 5 seconds;
"Live video on 511PA" opens 511PA's map on that camera in a new tab (press Show Video there), since
PennDOT only plays video on its own site. A radio incident near a PennDOT crash or closure shows it ("🚦 PennDOT:
Multi vehicle crash · US 22"), and incident popups list the closest cameras. The three layers are turned
on and off in the box at the top right of the map. In `config.toml`:

```toml
[traffic]
enabled = true
```

Cameras are only shown live: PennDOT doesn't allow recording them, so nothing is saved. Data is © PennDOT.

### Dashboard, cameras and official PennDOT events

After installation, open [Dashboard](http://localhost:3000/app#dashboard) or
[Cameras](http://localhost:3000/app#cameras) on the private transcriber. On phones check More.
Direct routes are /dashboard and /cameras. The shared guest link has neither page.

* Customize dashboard chooses the first panel, visibility, row density and refresh interval.
  Low power checks every 120 seconds instead of 30. This only changes visible dashboard requests.
  PennDOT polling follows poll_s in the traffic section. Browser storage holds these preferences and filters.
* Filter Live events, Planned and Winter roads by county and text. Closure and hazmat filters apply to
  events. Select Show on map or Nearby cameras for the event location. Planned events and winter conditions
  are optional map layers. Only live events match radio incidents. Check the source and update time before
  relying on a listing. A failed refresh can leave older results displayed.
* Search cameras by road, name or direction. Star favorites, select a camera view and adjust tile size or
  refresh (manual, 15, 30 or 60 seconds). Manual mode still requests the first picture. Nearby results use
  straight-line distance. A receipt timestamp does not tell you when PennDOT captured the picture.
  Video opens on 511PA when available. No password is needed for the public camera directory.

#### Official RCRS setup for Windows

1. Install the updated transcriber first. In the installed transcriber folder, run setup-penndot.bat as
   the Windows user that runs the transcriber. Enter the service ID alone, followed by the case-sensitive
   password. The helper stores a Windows user-protected file in the configured data directory.
   It does not contact PennDOT or edit config.toml. Run it again to replace a password.
2. Edit the existing [traffic] section in config.toml. Keep only one copy of each setting.
   Set enabled = true, cameras = true and rcrs = true. Keep your preferred area and polling interval.
   If rcrs is absent or false, public 511PA remains the source.
3. Restart the transcriber and check Dashboard for RCRS and the three update times. If the service runs
   under another identity, the encrypted file may be unreadable. A complete pair of process environment
   variables SDRTRUNK_RCRS_USER and SDRTRUNK_RCRS_PASSWORD overrides the file. Do not put credentials
   in web pages, batch files, screenshots, source control or URLs.
4. Missing credentials or an unavailable live feed triggers public 511PA fallback. Authentication rejection
   pauses official requests until restart. Check the account, replace it if needed and restart.
   To disable official feeds, set rcrs = false and restart. To remove saved access, also delete only
   rcrs-account.dpapi from the data directory and remove any account environment overrides.

When private live data comes from RCRS, the friends' map receives no traffic events. Public 511PA camera
markers remain available. Keep the main service private. The new pages use the same network access as Calls.

## Listen live on your phone

The map's **🔊 Listen** button (or `/listen`) plays new calls as one live audio stream, like a radio app,
so it keeps playing with the phone locked. Tick the talkgroups you want; each call plays a few seconds
after it ends. The page remembers your picks.

Two ways to reach it from the iPhone:

- **Over Tailscale** (private): with the Tailscale app on, open the map and press Listen.
- **With NordVPN on** (the iPhone runs one VPN at a time): run `setup-listen-link.bat` once on the PC.
  It uses Tailscale Funnel to put only a listen-only copy of the page on the internet, at port 8443.
  Open the Listen page once over Tailscale (or on the PC) and copy the secret link under
  "Link for when NordVPN is on", then save it on the phone's home screen. Without the secret, the
  public address shows nothing, and the secret alone never shows the map, transcripts or settings. "Make a new
  link" replaces the secret if the link gets out. To turn the public link off:
  `tailscale funnel --https=8443 off`.

**✈ Mute aviation** (under Listen) silences the airport and helicopter channels everywhere at once: this
page, every phone, the PC speakers and the SDRTrunk window (View > Mute Aviation Audio does the same from
SDRTrunk). The calls are still recorded and transcribed, and still show on the aviation page. 121.5 is never
muted, so a mayday is always heard. Friends on the share link don't see the button.

Keeping Tailscale up on the PC alongside NordVPN: in the Tailscale menu turn on **Run unattended**, so it
starts with Windows. If Tailscale drops while NordVPN connects, add Tailscale under NordVPN's
**Split tunneling** settings. Settings are under `[listen]` in config.toml.

## Share the map with friends

Friends can see the incident map, the call log, call audio and live audio with a link and a
password, without Tailscale. They can only look: no Edit, Move, Remove, Mark seen, helicopters,
units board, settings or status.

1. Run `setup-listen-link.bat` once, if you haven't (it turns on the public HTTPS address).
2. Run `setup-share-link.bat`. Type a password (10 characters or more), or press Enter to get a
   strong one made for you. It prints the link to send your friends. The link is also shown on the
   Listen page (on the PC or over Tailscale) under "Map link for friends".
3. Friends open the link, type the password once, and stay signed in on that phone for 30 days.

How it's kept safe:

- Only the listen-only copy of the transcriber (127.0.0.1:3001) is on the internet, over HTTPS
  through Tailscale Funnel. The map lives under a long random address (`/g/<32 random characters>/`);
  every other address, including the real admin pages, answers "Not Found". Nothing shows at all
  until a password is set.
- The password is kept only as a scrambled scrypt hash in `data\share-password.txt`.
- Wrong passwords: an address is locked out for 15 minutes after 5 tries (longer each time), and
  after 30 wrong tries in an hour from anywhere, logins pause for 15 minutes. Friends already signed
  in aren't affected.
- Guests can only read. Changes of any kind are refused.

To change the password, run `setup-share-link.bat` again. To turn sharing off, run `stop-sharing.bat`:
the old link and password stop working and everyone is signed out. (The listen link keeps working;
`tailscale funnel --https=8443 off` turns off both.)

## Fire and EMS tone-outs

SDRTrunk's Two-Tone Paging decoder (turn it on under a channel's Additional Decoders) sends each tone-out
page here. The call log shows them between the calls, for example "Tone out: Station 4 Engine,
349.0 Hz + 832.5 Hz", usually just above the dispatcher's call. Pages whose tones aren't on SDRTrunk's
station list say "not on the station list"; add their tones to `paging_tones.csv` in the SDRTrunk
folder (User Preferences, Decoder, Two-Tone Paging, Open) with the name the dispatcher called.

SDRTrunk posts JSON to `/api/page`. Nothing needs setting up when both run on the same computer. If the
transcriber runs on a different computer, enter its address and your API key in SDRTrunk's Two-Tone
Paging preferences.

## Phone alerts

The transcriber can buzz your phone for a crash (MVA), a structure fire, or a tone-out for stations you
pick, for example "Structure fire / North 3rd Street & Northampton Street, Easton". Tapping the alert
opens the incident map. It uses the free **ntfy** phone app, but the transcriber answers the app itself,
so the alert text goes only from your PC to your phone. **Tailscale** (free) links the phone to the PC
over an encrypted connection, so this works away from home too.

iPhones can only be woken up through Apple. For each alert the transcriber sends a wake-up ping holding
nothing but a random id through ntfy.sh to Apple, and the iPhone then fetches the alert from your PC.
Set `wakeup_url = ""` to turn the ping off; an iPhone then shows alerts only when the app is opened.

Setting it up, once:

1. Install Tailscale on the PC (<https://tailscale.com/download>) and on the phone (App Store), and sign
   in to both with the same account. Leave Tailscale connected on the phone.
2. On the PC, open Command Prompt and run `tailscale serve --bg 3000`. The first time, it shows a link
   to turn on HTTPS for your Tailscale network: open it, approve, and run the command again. It prints
   this PC's address, like `https://desktop-j74k3qe.tail1234.ts.net`. Only your own Tailscale devices
   can open it.
3. In `config.toml`, add (or edit) the `[alerts]` section from `config.example.toml`: `enabled = true`,
   `base_url` set to that address, and the stations you want in `stations`. Restart the transcriber.
4. On the phone, install **ntfy** from the App Store, tap **+**, turn on **Use another server**, enter the
   same address, and enter the topic name `sdrtrunk-alerts`. Allow notifications when it asks.
5. Double-click **send-test-alert.bat** on the PC. The phone should buzz within a few seconds.

If an alert didn't reach the phone, look in `transcriber.log` for the lines starting with `Phone alerts:`: for
every alert they say what ntfy.sh and Bark answered (or why sending failed), naming the alert like
`zone alert Ab12Cd34Ef56`, the same name the `Phone alert:` line for it ends with. If Bark says it took the
alerts (`code 200`) but none appear in the Bark app's message history, open the Bark app once: Apple can change
the address it uses to reach the phone, and Bark only tells its server the new one when the app is opened (this
is what stopped Bark alerts from 2026-12-16 to 2026-12-20).

### Watch zones

A watch zone alerts for **any** call near a spot, whatever the call is about. Add one under `[alerts]`:

```toml
zones = [{name = "Home", lat = 40.6915, lon = -75.2100, radius_miles = 0.5, prefix = "DRONE LAUNCH REQUESTED"}]
```

A call alerts when the map places it, or the incident it joins, inside the circle. The alert reads like
"DRONE LAUNCH REQUESTED - MVA" with the place and what was said, once per incident. A call that only
names a road ("Concord Circle", with no house number or cross street) alerts when that whole road is
inside the circle, since a long road passing through could mean anywhere along it. A store, school or
other landmark from the street list counts the same way when every one of that name is inside the circle
(a chain with branches elsewhere only counts when the call names the town). Instead of `lat` and `lon`
you can give `address = "123 Main Street, Easton"`, looked up online once. When the transcriber starts,
its log lists the roads it found within each zone.

To leave out a place that calls all the time for things the zone isn't meant for, such as a nursing
home's medical calls, add `exclude` with its addresses as the map shows them:

```toml
zones = [{name = "Home", lat = 40.6915, lon = -75.2100, radius_miles = 0.75, prefix = "DRONE LAUNCH REQUESTED",
          exclude = ["4100 Freemansburg Avenue", "4098 Freemansburg Avenue"]}]
```

On Bark, watch zone alerts arrive as **Critical Alerts**, which sound even when the phone is on silent or
Do Not Disturb (iOS asks once to allow them for Bark; otherwise turn them on under Settings > Bark >
Notifications). MVA, fire and other `incidents` alerts and tone-outs are Time Sensitive, so they show
through Focus modes. Everything else (medevac landings, 121.5, dongle problems, summaries) is an ordinary
notification.

### Bark instead (iPhone)

If ntfy won't buzz the phone, the free **Bark** app can deliver the same alerts. Bark's server passes each
alert to Apple, so the transcriber encrypts it first with a key only your phone knows: Bark and Apple
see only scrambled text.

1. Install **Bark** from the App Store and allow notifications. Its home page shows a push address like
   `https://api.day.app/AbCdEf123/...`; the part after `api.day.app/` is your device key.
2. In Bark, open **Push Encryption** (encryption settings), choose **AES256** and **GCM**, and type or
   paste a 32-character key (letters and digits). Tap Done.
3. In `config.toml` under `[alerts]`, set `bark_key` to the device key and `bark_encryption_key` to the
   same 32-character key. `enabled = true` must be set too. Restart the transcriber.
4. Run **send-test-alert.bat**.

This needs the `cryptography` package; run **install.bat** again after updating if it is missing.

What alerts:

* An incident on the map whose type is in `incidents` (MVA and structure fire to start), once per
  incident, as soon as a call about it has an address. Calls with no address heard don't alert.
* A tone-out whose station name (from SDRTrunk's `paging_tones.csv`) contains one of `stations`, for
  example `stations = ["Station 4", "Easton"]`. The same station again within two minutes is skipped.
* Nothing older than `max_age_minutes`, so old calls mapped after a restart stay quiet.

## Signal quality per dongle

At the top of every hour SDRTrunk adds up how each dongle did and writes it in three places:

- The SDRTrunk log, one line per dongle and one per channel, for example
  `R820T 00000011: drift +0.42 ppm, channels off by 12 Hz, USB errors 0` and
  `Control South 852.5500 MHz P25-1: 97.1% of 41,203 messages decoded, lost sync 3 s, signal -42.0 dB`.
  Plain FM channels show their signal on calls and the background noise instead, since they have no error check.
- `signal_quality.csv` in SDRTrunk's logs folder, one row per channel per hour, to open in Excel.
- The **Last hour** column of SDRTrunk's Tuners tab, like `97% decoded, +0.42 ppm`.

SDRTrunk also sends the numbers to this service (the same address two-tone pages go to, ending in
`/api/signal`). Once a dongle has about six hours of history, a phone alert goes out when it gets worse than its
own normal: fewer messages decoding, the control channel dropping out, a weaker signal, more noise, frequency
drift, USB errors, or the dongle disappearing. Each problem alerts once, and again only if it clears and comes
back. The limits are in `[signal]` in `config.toml`; `alert = false` keeps the numbers without alerts.

## Airport and helicopter calls

Calls on the `[air_transcripts]` talkgroups (ABE Approach, Tower, Air Emergency, Helicopters by default)
are transcribed with aviation hints instead of the county ones: the phonetic alphabet, runway, squawk,
altimeter, niner, Allentown Tower and common call signs. The county cleanup (streets, unit numbers,
10-codes, dispatch times) is skipped for them, and aviation cleanup is used instead: tail numbers read in
the phonetic alphabet become compact ("November 8, 1, 2 Lima Foxtrot" -> N812LF), numbers read digit by
digit after runway, heading, squawk, altimeter, wind, ILS or RNAV are joined ("runway 2, 4" -> runway 24),
and a few mishearings are fixed ("Fox Street" -> Foxtrot, "squad 3353" -> squawk 3353).

Pilots overhead are much louder than the tower. Each speaker in a call is brought to the same level before
Whisper hears it (`level_speakers`), and SDRTrunk itself now sets AM audio by how hard the voice modulates
the carrier rather than by signal strength, so live listening is even too.

To add your own air hints (airline call signs you hear a lot), put one per line in `air-vocabulary.txt`
next to `config.toml` and restart the transcriber.

## Settings page

Open **Settings** from the call log or the map (`/settings`) to change things without opening files on the PC:

- **New codes heard**: 10-codes, signals and fire/EMS station numbers heard at least twice that aren't in
  codes.csv yet, with example calls to play. Type what one means and tap Add; Ignore hides mishearings
  (kept in `data\ignored-codes.txt`).
- **Vocabulary**, **Unit codes** (codes.csv) and **Learned corrections** (corrections.csv): apply at once.
- **Fire Scan department names** and **phone alert distance** (the first `[alerts]` watch zone and the
  12-hour summary's "close to home"): apply at once, and are kept in `settings-from-page.json` next to
  config.toml, which wins over the same settings in config.toml.

Each save copies the old file to `data\settings-backups` first (the last 20 of each). The page is not on
the friends' share link, so guests can't open or change it.

## Fixing transcripts

Each call on the call log page has an **Edit** button. Type the right words and press Save. The words
you replaced are learned (for example "never mind" -> "Nevin"). The page shows what it learned, with an
Undo for each. Single everyday words ("the", "yes"), added or removed words, and changed numbers are
treated as one-off fixes and not learned.

A fix is used from the **second time** you make it: the first time it is only noted ("seen once" in
`corrections.csv`), so a word that was wrong in just one call doesn't change that word in every later call
on every talkgroup. Make the same fix again on another call and from then on it is fixed in every later
call and given to Whisper as a spelling hint. Fixing the same words twice in one call counts as one
time. Fixes learned before this rule keep working as they did.

Everything learned is in `corrections.csv` (columns heard, correct, talkgroup, hint, count, source). You
can edit it in Excel or Notepad, and changes apply without a restart. Add a talkgroup to a row to apply it
only on talkgroups whose name contains that text. Set hint to "no" to keep a word out of Whisper's hints.
To use a "seen once" fix right away, change its source to "learned" (or its count to 2).

To check whether changes help, run **compare-transcripts.bat**. It runs the 50 newest calls, plus every
call you fixed by hand, through Whisper both the old way (no cleanup) and the new way. Then it opens a
side-by-side report that scores both against your fixes. The transcriber can keep running while it works.

### Whisper check

Fixes made with Edit start from Whisper's own text, so they tend to keep some of its mistakes. For an
honest score, open **Whisper check** from the call log. Press "Add 30 more calls" to get calls from the
last two weeks, spread over your talkgroups. Play each one and type what you hear; Whisper's version
only shows after you save. Press Skip for a call you can't make out. What you type there doesn't change
the call log, and those calls' audio is never cleaned up.

Then run **whisper-check.bat**. Its report gives the share of words Whisper got wrong, overall and per
channel, its most common mistakes, and suggested lines for `corrections.csv` and words for
`vocabulary.txt`. "As logged" is what the service saved at the time. `whisper-check.bat all` also tries
large-v3, large-v2 and distil-large-v3.5 (they download the first time, about 6 GB in all).

### Hints learned from your calls

Whisper also gets street and unit names learned from the call log, so nothing needs to be kept up by hand:

- **Going on now:** the streets, landmarks and units of incidents with a call on the map in the last hour.
  A follow-up call like "2011 on location, Northampton Street" then comes out spelled the way dispatch
  said it.
- **Most heard:** the places found most often in each talkgroup's calls over the last 30 days, and the
  unit call signs said most often (three times or more). These are better hints than the biggest roads,
  many of which hardly ever come up on the radio.

- **Who is talking:** the call sign of the unit talking in this call, and of the units heard on the same
  talkgroup in the last 10 minutes (up to 8, the newest first). SDRTrunk sends each call with the radio
  ID of the talker and its alias, which the call log shows in the From column, for example
  `1783 (1117083)`. When the alias is a call sign (`1783`, `17-81`, `Medic 27`), that is the hint. When
  it is a name (`County`, `Dispatch`) or the radio ID itself, the hint is the call sign the program
  learned that radio says (section "Who is talking" further up), once it has heard it at least twice. So a call from 1783
  that says "83 to 46" gets 1783 in its hints (and 1746, if 1746 was heard on the talkgroup lately), and
  1746's answer gets both. A call sign that `codes.csv`
  knows as a unit is written as one number (`17-81` becomes `1781`). A call with no radio ID and no
  alias, on a talkgroup where no unit was heard lately, gets the same hints as before.

They take up to 160 characters of the hint list, and the units of the call up to 50 (see the shares
below). Settings are under `[hints]` in config.toml; `enabled = false` turns them all off. To see whether
the learned hints help, run **compare-hints.bat**: it runs the same calls without and with the learned
hints, the units of the call (who is talking and the units heard lately) included, and scores both
against your fixes.

### How the hint list is shared

Whisper only reads about 600 characters of hints, and all the lists together are often twice that. So
each kind of hint has its own share of the 600:

| Kind | Share (characters) | Comes from |
| --- | --- | --- |
| Streets and landmarks | 160 (about 8-10 names) | `places.csv` |
| 10-codes | 60 | `codes.csv`, rows with `prompt` = `yes` |
| Learned corrections | 80 | `corrections.csv` (words fixed on the call log page) |
| Hints learned from your calls | 80 | the call log (above) |
| Who is talking and the units heard lately | 50 (about 6 call signs) | the call log (above) |
| Your vocabulary | 170 | `vocabulary.txt` |

The 50 for the units of the call come from the learned hints (30: their units are the talkgroup's most
heard of the month, while this list names the ones on the air right now) and from your vocabulary (20,
one or two of its first lines when the list is full). A call with no units to name gives the 50 back,
so its learned hints keep 110 and your vocabulary 190, as before. The units of the call come right
before your vocabulary, the unit talking last of them.

A long list is cut to its share, so it can no longer push the others out. Before the shares, the
vocabulary and the learned hints filled the whole list and not one street name reached Whisper. Room a
list does not need goes to the others, so when everything fits nothing is cut and the list is exactly
what it was before the shares. Each list keeps its most important terms: the biggest roads of the
talkgroup's town, the codes lowest in `codes.csv`, the most often fixed corrections, the incidents going
on now, and the **last** lines of `vocabulary.txt`. A name in two lists (a code that is also in
`vocabulary.txt`) goes in once, and is not lost when one of the two lists is cut. Spoken codes are still
written as 10-4 after Whisper, whether or not they were in the list. compare-hints.bat and
whisper-check.bat use the same shared-out list as the service.

**What this means for vocabulary.txt.** When the hint list is full, vocabulary.txt gets about 190
characters (more when the other lists leave room), and its **last** lines are kept first: lines near the
top of a long file no longer reach Whisper. So you may want to:

* move the names you need most to the bottom of the file, and
* take out names that are also in `codes.csv` (with `prompt` = `yes`) or in `corrections.csv`. They
  still reach Whisper through those lists (unless that list is long enough to be cut too; the log line
  below shows it), and their room in vocabulary.txt goes to your other names.

`transcriber.log` has one line per call saying what the list held, for example
`Call 528001 hints 598: places 10/25 codes 8/15 fixes 10/21 learned 6 talkers 3 vocab 23/36`.
598 is how many characters the list has. "places 10/25" means 10 of the 25 street names offered made it
in; a single number means none of that kind was cut ("fixes" are the learned corrections, "talkers" the
unit talking and the units heard lately; a call with none has no "talkers"). The
terms themselves are not written to the log. Air calls use their own list and get no line. The line adds
about 30% to the size of the log, so each of its three files (transcriber.log and two older copies) now
holds up to 2.6 MB instead of 2 MB, and the log still goes back about as many hours as before.

### Self-check and careful retry

Every transcript is checked for signs that Whisper got it wrong:

- Whisper itself was unsure (the "low confidence" mark).
- A street name that isn't in your street list (`places.csv`), such as "Northbampton Street".
- A fire or EMS unit whose station isn't in `codes.csv`, such as "Engine 9711".
- Words going round in a loop, or far too many or too few words for how long the call was.
- When call summaries are on, the Ollama model also reads calls Whisper was only middling sure of and says
  whether they look garbled. It only says yes or no; it never changes the text.

A call that looks wrong is run through Whisper a second time with slower, more careful settings (a wider
search and more tries, at temperatures up to 0.4 like the first try; higher ones mostly add made-up words).
The version with fewer problems is kept, with two guards: a second try that leaves out a street or unit
the first try had right is never kept, and neither is one that just leaves out a misheard street or unit
(it has to hear something in its place). On the call log the call is then marked
**rechecked** (the second try came out clean, with the first try shown underneath) or **still unsure** with
what looked wrong, so you know which calls to listen to. Only flagged calls take the extra second or two.
Settings are under `[self_check]` in config.toml; `enabled = false` turns it off, `retry = false` only
marks the calls. Both versions of every careful retry (the one kept and the one thrown away, each with
Whisper's confidence and what looked wrong) are saved in the call log's database, in a table of their own,
so it can be checked later how often the retry really helps. The call log page doesn't show them.

### Overnight second look

When a call comes in, Whisper only knows what was said before it. By night, the calls after it are in too.
The second look uses that: between 1:00 and 5:00 it takes the calls marked **still unsure** in the last
24 hours and runs each through Whisper once more, carefully, with the streets and units of the calls around
it on the same talkgroup (and of its incident on the map) as hints, and once more with the call just before
it as the words said last. The self-check scores each new version. A new version replaces the call log's
only when it is really better, by the same rule as the careful retry (it never wins by leaving out a street
or unit). When call summaries are on, the Ollama model also picks among Whisper's own versions; it never
writes words of its own, and a version that just copies words from another call is never used.

- **Off by default.** Switch it on with **Second look > On** in the tray icon's menu (no restart needed),
  or copy the `[second_look]` section from `config.example.toml` into `config.toml` (replace any older,
  commented-out `[second_look]` lines you have), set `enabled = true` and restart the transcriber. It needs
  the self-check on and the faster-whisper backend.
- **It never gets in the way of live calls.** It uses the Whisper model already loaded, one run at a time,
  and starts a try only when the transcriber has nothing to do and no call has come in for 15 seconds
  (`quiet_seconds`). A call that comes in waits at most for the one try already running (a few seconds).
- **Night hours and amount:** `start_hour` and `end_hour` (local time, may wrap past midnight), and at
  most `max_calls` calls a night (300). The log says how many were looked at and changed when the hours end.
- **On the call log** a changed call is marked **second look** (hover for how), shows "before the second
  look:" with the old text, and has an **Undo** link that puts the old text back. Undo does nothing if you
  fixed the call by hand since; your fix stays. A call is looked at only once, also after an Undo.
  If the new text had put the call on the map, Undo leaves it there; if that place is wrong, use
  **Not an incident** under the call in its popup on the map.
- A changed call gets what a hand fix gets: who is talking is worked out again, and a call that wasn't on
  the map is tried again. Its call summary is not rewritten.
- Every version Whisper made at night is kept in the database, like the careful retry's.

**Working it by hand.** Right-click the tray icon and open **Second look**. Its top line says whether it is
on or off and why (`config.toml`, or "set by hand"), what it is doing (looking at calls, waiting for a quiet
moment, paused, done for tonight, or when the next night starts) and how many calls the last pass looked at
and changed. Below that:

- **Run now** starts a pass right away, also in the daytime, with the same care as at night: it still
  waits until the transcriber is idle and the radio has been quiet for `quiet_seconds`, and a live call
  waits at most for the one try in hand. It stops when no unsure calls are left, when the night's
  `max_calls` is reached (calls looked at with Run now count towards that night, which runs from noon to
  noon), or when you pause it or switch it off. If there is nothing to do it says why in a small window.
- **Pause tonight** stops it until the next night's `start_hour`: pressed during the night hours, for the
  rest of that night; pressed in the day, for the coming night. A try already running finishes first (a few
  seconds). It is ticked while paused; click it again, or use Run now, to end the pause.
- **On / Off** switch it without a restart. Off also stops a pass that is going on, after the try in hand.

The call log page shows the same line at the top, with a **Run now** button when a pass can start (it
updates every few seconds; friends on the share link never see it or reach it).

On, Off and the pause are kept in `data\second-look.json`, so they stay after a restart or an update, and
**they win over `enabled` in config.toml** (which is never changed). To go back to what config.toml says,
delete `data\second-look.json` (the tray then shows "(config.toml)" again). If another program (a virus
scanner, an editor) has that file open, a click may answer "Couldn't save second-look.json just now": click
again in a moment.

To see what it would do without changing anything, double-click **second-look.bat** (the 20 newest unsure
calls; `second-look.bat 50` for 50). It opens a report in your browser. The transcriber can keep running,
but this loads a second copy of Whisper (about 1.5 GB on the card) while it works, so run it at a quiet time.

## Call summaries

Ollama, a free program that runs AI language models on your own PC, can write a short summary for each
incident on the map, for example "Two-car MVA at Route 22 and 25th Street, one patient, Medic 2081
transporting BLS", plus tags such as *injuries* or *road blocked* and the latest status (active, under
control, cleared, canceled). The summary is written again a little while after each new call joins the
incident. Long calls (25 words or more) also get a one-line summary on the call log. Summaries show on the
map, on the call log, and in SDRTrunk's Incidents tab, marked **AI**. Nothing leaves your PC.

The summaries come from the transcripts, so they are only as good as the transcripts. They never change
how calls are grouped into incidents.

Setting it up, once:

1. Install Ollama for Windows from <https://ollama.com/download>.
2. Double-click **start-ollama.bat** in the transcriber folder. It finds the GTX 1070 Ti by its UUID
   (start-transcriber.bat does the same for the 1070, so the two never share a card), starts Ollama on it in a minimized window, and the first time downloads the model
   (`qwen3.5:9b-q4_K_M`, Qwen 3.5 9B, about 6.6 GB; update Ollama first if yours is older than early 2026). It also turns off Ollama's Vulkan support, which would otherwise see the 1070 too, and closes the Ollama tray app (and stops it starting with Windows), which would otherwise use the wrong card and keep trying to start a second Ollama.
3. In `config.toml`, add the `[summaries]` section from `config.example.toml` and set `enabled = true`.
   Restart the transcriber. The log says "Summaries: using Ollama" after the first one.

The launcher limits llama.cpp's system RAM prompt cache to 512 MiB with `LLAMA_ARG_CACHE_RAM`.
Older cached prompts can be evicted without reducing the model's context length or changing Whisper.

Run start-ollama.bat before start-transcriber.bat each time, or use start-everything.bat (see
"Auto-restart"), which does it for you. If Ollama isn't running, everything else works as before; the log says so once, and the
summaries catch up within a minute of Ollama starting. On start the transcriber also summarizes the last
24 hours of incidents that have none yet. Ollama lets go of the model after 10 minutes with no summaries
(`keep_alive` under `[summaries]`), because a loaded model also holds several GB of the PC's memory; the
next summary loads it again in a few seconds.

To use another Ollama model, set `model` under `[summaries]` in config.toml; start-ollama.bat reads it from
there. A model you made yourself with `ollama create` works too. The transcriber doesn't ask for a context
size (`num_ctx = 0`), so it uses the model's own and shares the loaded copy with other programs using the
same model; asking for a different size would make Ollama load it again.

Summaries never look at pictures, so start-ollama.bat remakes the model once without its image-reading
add-on (the vision projector, about 1 GB), keeping a copy with it as `<model>-with-images` for any other
program that needs it. Set `drop_image_addon = false` under `[summaries]` to keep the add-on.

Newer Ollama holds the model in a separate `llama-server.exe`; Stop all, Restart and start-ollama.bat close
it along with `ollama.exe` and the Ollama tray app, so no model is left holding memory. While it runs, the
watchdog closes the tray app whenever it comes back, and if the model ever loads partly onto the CPU
(`ollama ps` shows a CPU share) it unloads it so the next summary loads it all onto the card again (at most
every 30 minutes; the watchdog log says so).

To check that Ollama is on the card, run `ollama ps`: it should say `100% GPU`. `nvidia-smi` should show
about 6 GB used on the GTX 1070 Ti.

### Tone-outs on P25 talkgroups

SDRTrunk's Two-Tone Paging decoder only hears analog channels. When the tones go out on a P25 (digital)
talkgroup, the transcriber finds them in the call recordings instead: tone A for 0.3 to 5 seconds, then
a different tone B, or one tone of 6 seconds or more. They are logged with the other tone-outs and can
send phone alerts (`stations` under `[alerts]`).

Name them in `paging_tones.csv` next to `config.toml` (same format as SDRTrunk's list:
`tone_a,tone_b,name`). Unnamed tone-outs show their tones, e.g. "349.0 Hz + 832.5 Hz"; copy those numbers
into the file with the name the dispatcher calls right after the tones. Changes apply without a
restart. Settings are under `[tones]`; `talkgroups` limits the search to dispatch talkgroups.

Unnamed tones also get named by themselves (`learn = true`). Every few minutes the transcriber looks at
the last `learn_days` of unnamed tone-outs and at what dispatch said on that talkgroup from the tones
until 90 seconds later ("EMS 27", "Fire 54", "Station 20", a call sign like "Medic 2781", "62 committed",
or the station a dispatch starts with, "62, Tac 6, ALS ..."). Only station numbers in `codes.csv` count
when it lists stations, so a garbled "MS-6" isn't taken for a station 6. When the
same station was named after more than `learn_share` (half) of a tone pair's tone-outs that name a
station, more often than any other, and at least `learn_min_seen` times, the pair is added to `paging_tones.csv` with a "# Learned" note above it, and its
tone-outs already logged get the name. When the service varies ("Fire 20", then "EMS 20") the name is
"Station 20". Tones that start or end every fire call name a different station each time, so they stay
unnamed.

Learned names keep being checked as more tone-outs come in. When dispatch has since clearly been naming a
different station after a pair's tones, the line is changed in place with a "# Relearned ... (was EMS 6)"
note, and its tone-outs get the new name. "Fire 17" and "Station 17" are the same station, so that never
counts as a change. Lines you typed yourself are never changed: to keep a name of your own on a learned
line, delete the "# Learned" note above it.

The transcriber keeps the calls it read for this between runs, and each run reads only the calls that came in
or were changed since the one before (a call transcribed late, a transcript fixed by hand), with a full read
once an hour. The names it picks are the same as reading every call each time.

## 12-hour summaries

At 7 AM and 7 PM (`[recaps] times`) the service writes a recap of the 12 hours before: how many incidents
of each type, the busiest towns, tone-outs, medevac helicopter landings, and the most important incidents
with their latest update. With `[summaries]` on, the Ollama model adds a few plain-English sentences; without
it the recap has the counts and list only. Open it with **📋 12-hour summaries** on the map (each incident
in it is a link to the map), or in SDRTrunk under Transcripts > Summaries. **Make one now** writes one for
the last 12 hours straight away.

With phone alerts on, the 7 AM and 7 PM recap also goes to the phone, but it lists only important incidents
(fires, weapons, water rescues, cardiac arrests, gas leaks, crashes with injuries or entrapment, anything a
medevac helicopter landed at, long multi-service incidents) and ones within `close_miles` of home. Twelve
quiet hours send nothing. Home is `home_lat`/`home_lon`, or the first watch zone when those aren't set.
Recaps are kept in calls.db and survive a map rebuild. A recap missed while the PC was off for more than
6 hours is skipped rather than made late.

## Auto-restart

Double-click **start-everything.bat** instead of starting things one by one. It starts Ollama (when
`[summaries]` is on), the transcriber and SDRTrunk, each in its own window, and then keeps watching them
from its own window. Programs already running are left as they are and watched too.

Every 30 seconds it checks each one:

* **Ollama and the transcriber** must answer at their web address. An old transcriber still holding port
  3000 is stopped before a new one starts. A transcriber that is slow to answer but finished a call in the
  last 3 minutes is busy, not stuck (low memory or a pile of waiting calls), so it is left to carry on;
  restarting it would only add to the pile. That is only while it still holds port 3000: a transcriber
  that was closed or crashed just after a call is started again like any stopped program. After a restart,
  calls that waited are done one after every two new calls, so new calls still come first but old ones
  aren't stuck behind them.
* **SDRTrunk** must be running and its window must not be "Not responding" (the same thing Task Manager
  shows).

After 4 failed checks in a row (2 minutes) the program is closed and started again, and a Bark alert says
which one and why, e.g. "SDRTrunk restarted: It froze, so it was restarted at 3:12 AM." A program gets 3
minutes to start before it is checked. One that needs more than 4 restarts in an hour is left alone for an
hour with a "keeps failing" alert, so a real problem (an unplugged dongle, a bad setting) doesn't make it
restart all night.

To close SDRTrunk or the transcriber on purpose, close the **SDRTrunk watchdog** window first, or it
starts them again. The programs keep running when the watchdog window is closed. What it did is in
`watchdog.log` next to `config.toml`.

It finds SDRTrunk by looking at the SDRTrunk that is running. If SDRTrunk isn't running when the watchdog
starts, set `sdrtrunk` under `[watchdog]` in `config.toml` to its `bin\sdr-trunk.bat` (see
`config.example.toml`), or start SDRTrunk yourself once. The other settings are there too. When an update
gives SDRTrunk's folder a new name (it is `build\image\sdr-trunk-windows-x86_64-v<version>`), the watchdog,
the tray's Start and edit-mode.bat use the new folder by themselves, even if `config.toml` still names the
old one; set it to the new path to stop the "is gone" line in `watchdog.log`.

### Start everything when the PC boots

Double-click **autostart-on.bat** once. From then on, a minute after you sign in to Windows,
start-everything.bat starts by itself in a minimized **SDRTrunk watchdog** window. The minute lets the
dongles, the network, NordVPN and Tailscale finish starting; press a key in that window to skip the wait.
If a watchdog is already running it does nothing. **autostart-off.bat** turns it off again. (It is a
shortcut called "SDRTrunk Plus" in your Startup folder, which Task Manager also lists under Startup apps.)

That only starts once someone is signed in. To have everything come back by itself after a power cut or
a Windows Update restart, with nobody signing in, use the boot mode below, or let Windows sign you in by
itself (further down).

### Start before sign-in (no windows)

Double-click **boot-on.bat** once. Windows asks for permission and then for your Windows password (for a
Microsoft account, its password, not the PIN). From then on, a minute after the PC boots, Windows starts
the watchdog, Ollama, the transcriber and SDRTrunk in the background, whether anyone is signed in or not.
SDRTrunk runs with no window (its own built-in mode): it loads the playlist and starts the auto-start
channels by itself, and tries a channel again every 30 seconds for 5 minutes if its dongle wasn't ready.
Recording, streaming, the map, the phone pages and alerts all work as usual. It replaces autostart-on.bat
(its shortcut is removed) and Ollama's own start at sign-in, which would use the wrong GPU.

* **Tray icon:** a dot by the clock (drag it out of the "^" overflow to keep it in view). It starts when you
  sign in, with start-tray.bat, with start-everything.bat and at the end of every update. A start with no
  windows (at boot, or from Task Scheduler) cannot show it by itself: that runs out of sight of your desktop.
  If the dot is missing, double-click **start-tray.bat** in this folder. watchdog.log gets a `[tray]` line when
  it starts and when you close it from its menu. Green: SDRTrunk, the Whisper transcriber and summaries (Ollama) are all
  running. Orange: starting, edit mode or updating. Red: one stopped (a pop-up says which; the watchdog
  restarts it). Grey: the watchdog isn't running. Hover for a summary; double-click opens the map.
  Right-click for: each program's state, Open the map, PC speakers (on/off), Open SDRTrunk window (edit
  mode), Second look (Run now, Pause tonight, On/Off; see Overnight second look), Restart everything,
  Stop all, Start with windows, Update everything (runs the updater), Show the log, and Close this icon.
* **Windows while you're signed in:** when you sign in and everything is running with no windows (started
  at boot), the tray icon starts it all again with its normal windows, about a minute of radio traffic.
  Untick **Open the windows when I'm signed in** in its menu to leave things hidden. The updater follows the
  same setting, so after an update things start only once.
  Lock the PC rather than signing out: signing out closes the windows, and things stay stopped until
  the PC restarts or you sign in and use Start.
* **Only one watchdog:** a second watchdog doesn't start a second copy of everything. One with windows
  (start-everything.bat, the tray's Start with windows) always wins: if the no-window boot one is
  running, it is stopped and everything is started again with windows. A boot one that finds a watchdog
  already running leaves it be. And if two SDRTrunks are ever running at once (each gets "access
  denied" on the dongles the other holds), the watchdog closes both and starts one. Only SDRTrunk itself
  counts: other Java programs, such as a build or test run of SDRTrunk's code, are left alone.
* **Never hidden:** run boot-off.bat (the tray icon stays) and then autostart-on.bat. Everything then
  starts with windows a minute after you sign in, and nothing starts before you sign in.
* **Stop all** (tray menu) stops SDRTrunk, the transcriber, Ollama and the watchdog, and nothing starts
  again until you start it (no admin rights needed: it asks the watchdog to do it). A pop-up says when
  it's done and the dot turns grey. Restarting the PC starts everything as usual.
* **Start with windows** (tray menu) opens the programs' normal windows (SDRTrunk's full window, the
  transcriber's and the watchdog's black console windows). It has **Everything** (the watchdog, which
  starts all three and restarts any that crash) and **SDRTrunk only**, **Whisper transcriber only** and
  **Summaries (Ollama) only**. Whatever copy is already running is stopped first, so it never leaves two
  copies fighting over the dongles. A program started on its own isn't watched unless the watchdog is running, so it may stay stopped if it crashes.
* **Sound:** Windows only gives the speakers to someone signed in, so SDRTrunk can't play them at boot.
  The tray icon plays the live calls, the same stream as the phone's Listen page, about 3 seconds after
  each call ends. Untick PC speakers in its menu to stop the sound (it stays off until ticked again).
  `[pc_speakers]` in config.toml can limit it to some talkgroups or pick a sound output.
* **Changing channels or settings:** run **edit-mode.bat**. It stops the no-window SDRTrunk and opens the
  normal window (also in the tray menu). Make your changes, close the window, and the no-window copy
  starts again within a minute. The PC speakers go quiet meanwhile, because the window plays the calls itself.
* **What's happening:** watchdog.log and transcriber.log in this folder (transcriber.log also says what
  the program was doing whenever one call took over a minute, under STUCK), and SDRTrunk's own log (View > Application Log Files
  in edit mode). Task Manager shows the programs under Details.
* **Updates:** run update-sdrtrunk-plus.bat (or Update everything in the tray menu). It pauses the
  watchdog, asks to close the programs (type **C**: they have no windows), updates, then starts everything
  again once (with windows, or through the boot task when Open the windows when I'm signed in is unticked)
  and the tray icon. Nothing restarts in the middle of the build.
* **boot-off.bat** goes back to the normal way (run autostart-on.bat for start at sign-in).

### Auto sign-in instead

The simpler choice, with no background mode: let Windows sign you in by itself:

1. Settings > Accounts > Sign-in options: turn off "For improved security, only allow Windows Hello
   sign-in for Microsoft accounts on this device".
2. Press Windows+R, type `netplwiz`, press Enter, untick "Users must enter a user name and password to use
   this computer", click OK and type your Windows password (for a Microsoft account, its password, not the
   PIN).

Anyone who can touch the PC then gets in without a password, so only do this if that's fine. To go back,
tick the box again. For a PC that also loses power, set "Restore on AC power loss" (sometimes "After power
failure") to On in the BIOS so it turns itself back on.

## Accuracy tips

* Whisper invents words on noise. `junk_filter` drops a whole call of "Thank you." heard with low
  confidence, cuts loops ("10-4, 10-4, 10-4...") to one copy, and removes counting runs and echoes of
  the hint list. The units heard lately on the talkgroup are not taken for an echo, so a dispatcher
  reading out three of them ("1746, 1750, 1783") keeps them. That holds for a unit that is also in your
  vocabulary or learned hints, so "Medic 27, Engine 12, Ladder 5" on a fire talkgroup stays. Only a call
  that is nothing but those units, in the hint list's order, that Whisper marked as unsure, is dropped as
  an echo; if Whisper gave no confidence for it (whisper.cpp can leave it out), the call is kept.
* A "Thank you." or "Bye." tacked on at the end of real speech is dropped when Whisper itself marked it
  unlikely; one Whisper was sure of stays, as dispatchers really say it. (This one is done as Whisper's
  words come in, like "Thanks for watching", so it works with `junk_filter` off too.)
* Whisper sometimes writes Korean, Chinese, Cyrillic or Arabic on noise, even with `language = "en"`.
  `english_only` blocks those characters while Whisper writes (faster-whisper) and removes any left
  afterwards; a call that is mostly another script is dropped.
* Keep vocabulary.txt to your own names. Whisper repeats hint words back on unclear audio, and the old
  sample terms ("Engine 12", "Main Street") are now ignored for that reason. When the hint list is full,
  vocabulary.txt gets about 190 characters and its last lines are kept first, so put the names you need
  most at the bottom and leave out names already in codes.csv or corrections.csv ("How the hint list is
  shared").
* Whisper invents words on silence. The service drops calls shorter than `min_duration_s`, runs voice
  activity filtering, discards segments Whisper flags as non-speech, and treats each call on its own.
* Each call is cleaned before Whisper hears it (`[audio]` in config.toml): only the voice band is kept,
  steady tones such as paging tones are cut out, and the speech is brought to a standard level so quiet
  channels transcribe as well as loud ones. The saved recording is not changed. The log line for a call
  says how many seconds of tones were cut.
* Calls that are only a Morse-code station ID (many short beeps on one pitch, like Nancy FD's every
  half hour) are not transcribed and are left out of the call log (`hide_station_ids` under `[audio]`).
* A good vocabulary list helps more than any other setting with unit and street names.
* Clean decoding matters most: transcripts are only as good as the audio SDRTrunk produces.

## Development

```
pip install -r requirements.txt pytest httpx
python -m pytest tests
```

The tests post uploads laid out byte for byte the way SDRTrunk's `RdioScannerBuilder` builds them, and
use stand-ins for both Whisper backends, so they run without a GPU or a model download.

### Learned hints during startup

When learned hints are enabled, live calls can proceed while the history scan runs in the background.
The first calls still use current incident context and configured vocabulary. Historical suggestions appear
when the scan finishes. Later refreshes keep the previous counts available. Offline comparisons still wait
for the requested history. Slow-call logs separate preparing Whisper hints from cleaning audio.

## Adaptive workload management and review

Open /app#dashboard on the private transcriber. Under Customize dashboard enable System health and
Second Look. CPU, available RAM, NVIDIA load and memory, recent SDRTrunk loss warnings and both queues
help explain why background jobs are waiting. A missing reading is unknown. Use Refresh for the latest
cached sample. Second Look offers Turn on/off, Run now and Pause tonight/Resume when applicable. Run now
requests a pass subject to the nightly limit, live traffic and system load.

Adaptive scheduling defaults on. In config.toml, copy the [workload] section from config.example.toml only
if you want different settings. Restart after changing it. Two high CPU or GPU samples (90% and 95%
respectively), low available RAM (under 1024 MiB), low free VRAM (under 512 MiB on either GPU), or recent
reported radio losses can defer new summaries, scheduled recaps and Second Look. Two calm readings clear
sensor pressure. Live calls take priority. Inference already running may finish. Manual recaps bypass the
gate. Set enabled = false in [workload] to restore previous scheduling. Set gpu = false to skip NVIDIA
sampling. Neither control reassigns the cards. The service checks for radio warnings in the recent tail
of sdrtrunk_app.log. Set log_path to the file if automatic detection fails.

Summaries may proceed after a single warning reporting less than 100 ms of loss in the last
60 seconds when all other checks pass. Two warnings or one report of 100 ms or more still pause
them. Second Look and scheduled recaps still defer for any loss warning.

**Summary queue** separates work ready now from scheduled jobs, including incident delays and retries.
Oldest pending includes both. Jobs/min tracks queue entries cleared over up to five minutes, including
short calls skipped without model inference. The estimate covers ready work assuming no new arrivals.
A dash means there is no usable rate or no ready work. Paused time counts waits for admission or a
shared background slot while work is due, accumulated since service start.

**Recent tuner warnings** shows up to 12 warnings seen since startup. Loss is an estimate over the
reported interval. Nearby CPU, free memory, monitor wake delay and Java GC pauses provide context
for up to ten minutes. Windows can overlap. USB error counts cover the tuner report interval on
supported controllers. Zero can also mean the driver has no counter. A dash means unavailable.
These readings cannot identify a cause on their own.

### Accuracy review

Click Accuracy review on Dashboard or open /accuracy. Refresh reads up to 1,500 recent completed calls
without running a model. Each call list shows at most 50. Here is how to use it:

- Listen to a Second Look change and rate it Better, Similar or Worse. Clear rating removes your vote.
  Ratings never change the transcript. Use Calls for corrections or Undo. Counts of changes alone do not
  measure accuracy. Manual edits and undone changes are excluded from the ratings tally.
- Still unsure lists calls that need a human check. Patterns show repeated three-word openings by channel
  label. Vocabulary lists words repeatedly introduced by hand edits. Review suggestions for names and
  errors before adding them to vocabulary.txt. Neither list automatically changes prompts or learns rules.
- For clickable words, add word_timestamps = true to the existing [faster_whisper] section and restart.
  This defaults off because alignment costs extra inference time. It applies to new faster-whisper calls,
  with no backfill. Amber means Whisper assigned a probability below 70%. Scores describe raw model words,
  before code expansion and corrections. Click a word for a short excerpt of the original recording.
  Deleted recordings cannot play. Turn timing off and restart if latency or sample loss increases.
