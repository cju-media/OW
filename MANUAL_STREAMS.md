# Manual stream links (`manual_streams.json`)

The OW viewer's **Watch Service** button normally finds a service's stream in
`cju-media/FCCLA-Youtube-Checker` → `data/playlist_streams.json`, which only lists
videos in the worship playlist. A stream that's **unlisted and kept out of that
playlist** (the 5pm Children's Christmas Eve, for example) is never there, so
its page has no button unless it's listed in [`manual_streams.json`](manual_streams.json).

`OW HTML/OW.html` checks this file first. If the OW's key is in it, the button
opens that URL and the playlist list isn't consulted.

## Adding a service

1. **Find the OW's key.** It's the key in [`OWs/index.json`](OWs/index.json) and
   the end of the program link: `https://www.fccla.org/ows/<key>`.
   - Sunday (no time in the file name): `12-27-26`
   - A service with a time: `12-24-26-5pm`, `12-24-26-8pm`, `12-24-26-530pm`
     (minutes stay in the key, with no colon)

   The OW has to be uploaded already, or there's no key yet.
2. **Get the stream's watch URL**: `https://www.youtube.com/watch?v=<id>`. Only
   `youtube.com` and `youtu.be` links are accepted; anything else is ignored.
3. **Add an entry**, keeping the file valid JSON (commas between entries, none
   after the last):

   ```json
   "12-24-26-5pm": {
     "url": "https://www.youtube.com/watch?v=ykDHiyGqRv0",
     "title": "A Children's Christmas Eve (unlisted)"
   }
   ```

   `title` is only a note for people reading the file. A plain string also works:
   `"12-24-26-5pm": "https://www.youtube.com/watch?v=..."`.
4. **Commit to `main`.** The page reads the file from
   `raw.githubusercontent.com`, so the button changes within a few minutes (that
   copy is cached for up to 5), with no Pages deploy. Check with
   `python3 -m json.tool manual_streams.json` first: a broken file is ignored and
   every page goes back to the playlist list, so nothing breaks, but no manual
   link works either.
5. **Check it**: open `https://www.fccla.org/ows/<key>` and confirm Watch Service
   opens the right video.

## Things to know

- **This repo is public.** An unlisted link in this file can be read by anyone.
  It's on the public program page anyway once listed, so only add streams that
  are meant to be reachable from the program.
- **Playlist streams don't need an entry**: they're found by date and time on
  their own. An entry still works for one and pins its link, so a service whose
  stream is in the playlist but should always open a particular video can be
  listed too (last year's 5pm, `12-24-25-5pm`, is listed this way).
- **Changing a stream:** edit the URL. **Removing:** delete the entry; the page
  falls back to the playlist list.
- **No match is better than a wrong one.** A playlist stream only counts for an
  OW with a time in its key if it went live within 90 minutes of that time
  (`MAX_STREAM_OFFSET_MINUTES` in `OW HTML/OW.html`). Without that check, the 5pm
  page linked to the nearest stream that day, which could be the 8pm one.
- Tech-Info's livestream pipeline (`Youtube Processing/create_youtube_stream.py`)
  only makes public, playlisted streams, which don't need an entry here.

## Showing a service only at certain times

`CURRENT_ONLY_BETWEEN` in `OW HTML/OW.html` makes a service the one the viewer
opens on only inside a set window (Pacific), and passes over it otherwise. The
12-24-26 5pm children's service uses it: current 3pm–6pm on 12/24, with the 8pm
current before and after. Tech-Info's `order_worship_playlist.py` puts that
stream in the worship playlist (what fccla.org/live plays) for the same window.
