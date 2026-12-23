"""Build the data behind archive/index.html from the OW PDFs and the video lists.

Reads OWs/index.json and its PDFs, service_streams.json, sermon_videos.json,
song_videos.json, song_times.json and archive/corrections.json. Writes
archive/data.json (services, their music and sermon, with a moment in the
livestream for each) and archive/text.json (the full text, loaded for searches).

    pip install pypdf==6.17.0 && python scripts/build_archive.py

sync-song-videos.yml runs it when any of those files changed. Lines printed as
"CHECK ..." reach that run's summary; settle them in archive/corrections.json.
"""

import json
import re
import sys
import unicodedata
from concurrent.futures import ProcessPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEASON = r"(?:A )?(?:(?:Advent|Lenten|Lent|Easter|Eastertide|Christmas|Christmas Eve|Epiphany|Palm Sunday|" \
         r"Pentecost|Pride|Baptism|Congregational|Opening|Closing|Organ|Musical|Choral|Music|Rung|Special|Youth|" \
         r"Communion|Meditation|Offertory|Bell|Ringing)\s+)*"
HEAD = re.compile(r"^\s*\*?\s*(" + SEASON +
                  r"(?:Hymns? of [A-Z]\w+|Hymn for (?:the|our) \w+|Hymn|Carol|Introit|Anthem(?: for \w+)?|Offertory|"
                  r"Response|Gift|Music(?: (?:of|for|from) (?:the )?\w+)?|Prelude Concert|Prelude|Postlude|"
                  r"Processional(?: Hymn)?|Antiphon|Song|Musical Offering|Christmas Tide Carol|Reflection|"
                  r"Communion|Solo|Benediction Response))\s*[.:]?(?:\s{2,}|\s*$|\s+(?=[“\"‘]))(.*)$")
SERMON = re.compile(r"^\s*\*?\s*(?:Christmas |Easter |Communion )?(Sermon|Homily|Message|Reflection)(?:\s{2,}|\s+(?=Rev\.))(.*)$")
STOP = re.compile(r"^\s*(?:\*|Chiming of|Welcome\b|Words of|Prayer|Sermon\b|Invitation|Inside The Music|Please (?:be|stand|join)|"
                  r"Reading|Life at|The Lighting|Lighting|A Reading|Announcements|Children|One License)", re.I)
MUSIC_NOTES = re.compile(r"^\s*(?:About|Inside) the Music", re.I)
CLERGY = re.compile(r"\b(?:Rev\.|Rabbi|Pastor)")
PLAYERS = re.compile(r"\b(?:Choir|Laude|Commonwealth|Soloists?|Conductor|Director|Piano|Organ(?:ist)?(?:-in)?|Quartet|Quintet|Trio|Ringers|"
                     r"Violin|Viola|Cello|Flute|Guitar|Harp|Bells|Percussion|Duet|Trumpet|Oboe|players|Ensemble|Vocals?|"
                     r"treble voices|Tenors|Sopranos|Choristers|Orchestra|Angelica)\b")


SKIP = re.compile(r"(?i)doxology|gloria deo|lord.s prayer|california|telephone")


def squash(text):
    return re.sub(r"\s+", " ", text or "").strip()


def norm(text):
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def unquote(text):
    text = squash(text)
    m = re.fullmatch(r"[“\"‘]([^“”\"]+)[”\"’]", text)
    return (m[1] if m else text).strip(" ,~")


def mostly_caps(text):
    letters = [c for c in re.sub(r"\b(?:arr|and|by|from|of|attr|text|music|words|c|mc|la|de|adapted|von)\b\.?", "", text, flags=re.I)
               if c.isalpha()]
    return bool(letters) and sum(c.isupper() for c in letters) / len(letters) > .75


SMALL = {"arr.", "and", "by", "of", "the", "von", "van", "de", "da", "di", "la", "text", "music", "words", "&", "from", "in"}


def nice_name(caps):
    """"KIRK MECHEM, arr. J.S. BACH" -> "Kirk Mechem, arr. J.S. Bach"."""
    caps = re.sub(r"^(?:words|text) (?:and|&) music(?: by)?:? *|^music(?: and text)?(?: by)?: *|^music and text by ", "", squash(caps), flags=re.I)
    caps = re.sub(r",\s*,", ",", re.sub(r"\bDR\.", "Dr.", caps)).strip(" ,")
    out = []
    for word in squash(caps).split():
        if word.lower().rstrip(",:") in SMALL and out:
            out.append(word.lower())
        elif "." in word and len(word) <= 6:
            out.append(word if word.lower() != "arr." else "arr.")
        elif word.isupper() and len(word) > 1:
            w = re.sub(r"(^|[-/])([^-/]+)", lambda m: m[1] + m[2][:1] + m[2][1:].lower(), word)
            w = re.sub(r"^(Mc|O[’'])([a-z])", lambda m: m[1] + m[2].upper(), w)
            out.append(w)
        else:
            out.append(word)
    return " ".join(out)


def split_columns(text):
    return [c for c in (squash(c) for c in re.split(r"\s{2,}", text)) if c]


def kind_of(head):
    h = head.lower()
    if "prelude" in h: return "prelude"
    if "postlude" in h: return "postlude"
    if "processional" in h: return "hymn"
    if "hymn" in h or "carol" in h or h == "music of the people" or "music of the" in h: return "hymn"
    if "introit" in h: return "introit"
    if "offertory" in h and "response" not in h: return "offertory"
    if "response" in h: return "response"
    if "anthem" in h: return "anthem"
    return "gift"


def organ_piece(line):
    """"Title (Composer) and Improvisation" -> {title, by}."""
    line = re.sub(r"^\s*•\s*", "", squash(line)).rstrip("/")
    line = re.sub(r"\s*\((?:b\. )?\d{4}(?:\s*[–-]\s*\d{4})?\)|\s+\d{1,2}:\d{2}$", "", line)
    line = re.sub(r"\s+and Improvisations?\s*$", "", squash(line), flags=re.I)
    m = re.match(r"^(.*\S)\s*\(([^()]*(?:\([^()]*\)[^()]*)*)\)\s*$", line)
    if m and re.search(r"[A-Z][a-zé]", m[2]) and not re.fullmatch(r"(?:from|Reprise).*", m[2]):
        by = re.sub(r"^(?:Attributed|Ascribed) to ", "attr. ", m[2], flags=re.I)
        return {"t": unquote(m[1]), "by": by}
    if re.match(r"(?i)^(?:improvisation|meditation)s? on ", line):
        return {"t": line}
    m = re.match(r"^(.{3,}),\s+((?:arr\. )?[A-ZÉ][\w.]+(?: [\w.’'-]+){1,3})$", line)
    if m and not PLAYERS.search(m[2]) and not re.search(r"(?i)minor|major|reprise|bwv", m[2]):
        return {"t": unquote(m[1]), "by": m[2]}
    m = re.match(r"^(.{4,}?)\s{0,}[–—-]\s+([A-Z][\w.]+(?: [\w.’'-]+){1,4})(?:\s*\(.*\))?$", line)
    if m:
        return {"t": unquote(m[1]), "by": m[2]}
    return {"t": unquote(line)}


def pieces_from(text):
    """(music items in program order, sermon or None)."""
    lines = [l.rstrip() for l in text.split("\n")]
    end = next((i for i, l in enumerate(lines) if MUSIC_NOTES.match(l)), len(lines))
    lines = lines[:end]
    items, sermon = [], None
    for i, line in enumerate(lines):
        m = SERMON.match(line)
        following = [l for l in lines[i + 1:i + 6]]
        if m and not sermon:
            cols = split_columns(m[2])
            who = [c for c in cols if CLERGY.search(c) or re.search(r"\bDr\.", c)]
            title = " ".join(c for c in cols if c not in who)
            if not title:
                # Everything up to the first blank line belongs to the title.
                more = []
                for l in following:
                    if not l.strip() or STOP.match(l): break
                    more += [c for c in split_columns(l) if not CLERGY.search(c)]
                title = " – ".join(more[:2])
            sermon = {"t": unquote(title), "by": squash(" & ".join(who))}
            continue
        m = HEAD.match(line)
        if m and (len(line) > 190 or SKIP.search(m[1])):
            continue
        if not m:
            # An unheaded piece: "Title      COMPOSER".
            cols = split_columns(line)
            if (len(cols) == 2 and len(cols[1]) > 7 and mostly_caps(cols[1]) and not mostly_caps(cols[0])
                    and 3 < len(cols[0]) < 80 and not PLAYERS.search(line) and not SKIP.search(line)
                    and not line.lstrip().startswith("*") and not CLERGY.search(line)
                    and not (items and items[-1]["t"] == unquote(cols[0]))):
                before = not any(it["k"] not in ("prelude",) for it in items)
                item = {"k": "prelude" if before else "gift", "t": unquote(cols[0]), "by": nice_name(cols[1])}
                who = [c for l in following[:3] for c in split_columns(l) if PLAYERS.search(c)]
                if who: item["who"] = ", ".join(who)
                items.append(item)
            continue
        head, rest = squash(m[1]), m[2]
        kind = kind_of(head)
        cols = split_columns(rest)
        if head.lower() in ("communion", "music", "gift", "response", "solo", "carol") and not cols:
            continue
        if kind in ("prelude", "postlude") and (not cols or re.search(r"Organist|Pianist|Piano|Organ\b|Dr\.|Ensemble|Guest", rest)):
            who = " ".join(cols)
            for l in lines[i + 1:i + 40]:
                if not l.strip(): continue
                if STOP.match(l) or HEAD.match(l) or MUSIC_NOTES.match(l): break
                s = squash(l)
                if len(s) < 4 or s == "TBD" or re.match(r"^[–-]|^(?:and|Family)\b|^\d+$|.*[a-z]\.$", s): continue
                if PLAYERS.search(s) and not re.search(r"\(|Concerto|Organ Interlude|Improvis", s): continue
                piece = organ_piece(l) if len(split_columns(l)) == 1 else \
                    {"t": unquote(split_columns(l)[0]), "by": re.sub(r"\s*\([\d–-]+\)$", "", split_columns(l)[1])}
                if len(piece["t"]) > 110: break
                if re.fullmatch(r"(?i)improvisations?|[A-G]b?\d", piece.get("by", "")): del piece["by"]
                items.append({"k": kind, **piece, "who": who})
                if kind == "postlude": break
            continue
        title = by = ""
        for c in cols:
            if mostly_caps(c) and (title or len(cols) == 1) and len(c) > 3: by = squash(f"{by}, {c}" if by else c)
            elif not title: title = c
            elif PLAYERS.search(c): following.insert(0, c)
            else: title += " " + c
        if not title:
            nxt = next((l for l in following if l.strip()), "")
            if STOP.match(nxt) or HEAD.match(nxt): continue
            parts = split_columns(nxt)
            title = parts[0] if parts else ""
            by = by or " ".join(p for p in parts[1:] if mostly_caps(p))
        m2 = re.match(r"^(.*\S)\s*\(([^()]+)\)$", title)
        if m2 and not by and re.search(r"[A-Z][a-z]+ ?[A-Z]?", m2[2]) and kind != "hymn":
            title, by = m2[1], m2[2]
        # Second line of a long credit, then the performers.
        who = []
        for l in following[:4]:
            if not l.strip():
                if who: break
                continue
            if STOP.match(l) or HEAD.match(l): break
            for c in split_columns(l):
                if PLAYERS.search(c) and not c.startswith(("“", '"')): who.append(c.rstrip(","))
                elif l.startswith("   ") and mostly_caps(c) and kind != "hymn" and len(c) > 5: by = squash(f"{by}, {c}" if by else c)
        # "As with Gladness DIX": a tune or composer one space after the title.
        m2 = re.match(r"^(.*?[a-z.!?’”\"]) ((?:[A-ZÉÈÖÜ&.,:’'-]+ ?){1,})$", title)
        if m2 and not by and len(m2[2]) >= 3 and not re.fullmatch(r"[IVX]+", m2[2]):
            title, by = m2[1], m2[2].strip()
        title = unquote(title)
        if len(title) < 2 or len(title) > 140 or CLERGY.search(title): continue
        item = {"k": kind, "t": title}
        if by: item["tune" if kind == "hymn" and "arr" not in by.lower() else "by"] = by if kind == "hymn" else nice_name(by)
        if who and kind != "hymn": item["who"] = ", ".join(who)
        items.append(item)
    return items, sermon


# --- Scripture ----------------------------------------------------------------

BOOKS = ("Genesis Exodus Leviticus Numbers Deuteronomy Joshua Judges Ruth 1_Samuel 2_Samuel 1_Kings 2_Kings 1_Chronicles 2_Chronicles "
         "Ezra Nehemiah Esther Job Psalms Proverbs Ecclesiastes Song_of_Songs Isaiah Jeremiah Lamentations Ezekiel Daniel Hosea Joel "
         "Amos Obadiah Jonah Micah Nahum Habakkuk Zephaniah Haggai Zechariah Malachi Tobit Judith Wisdom_of_Solomon Sirach Baruch "
         "Matthew Mark Luke John Acts Romans 1_Corinthians 2_Corinthians Galatians Ephesians Philippians Colossians 1_Thessalonians "
         "2_Thessalonians 1_Timothy 2_Timothy Titus Philemon Hebrews James 1_Peter 2_Peter 1_John 2_John 3_John Jude Revelation").replace("_", "\0").split()
BOOKS = [b.replace("\0", " ") for b in BOOKS]
ALIASES = {"Psalm": "Psalms", "Ecclesiasticus": "Sirach", "Song of Solomon": "Song of Songs"}
NUMBERS = {w: str(n) for n, w in enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1)}
REF = re.compile(r"(?:\b(1st|2nd|3rd|[123]|First|Second|Third|I{1,3})\s+(?:(?:Epistle|Letter|Book) (?:of|to) (?:the )?)?)?\b("
                 + "|".join(sorted({re.sub(r"^\d ", "", b) for b in BOOKS} | set(ALIASES), key=len, reverse=True))
                 + r")\b(?:,?\s+(?:chapters?\s+)?((?:\d+|" + "|".join(NUMBERS) + r")\b(?:\s*[:.]\s*\d+)?(?:\s*[-–&]\s*\d+(?:[:.]\d+)?)*))?", re.I)
READING = re.compile(r"^\s*\*?\s*(?:(?:A|The) )?(?:(?:Scripture|Gospel) )?Readings? (?:from|of)\b", re.I)
# Christmas Eve's lessons: "The Promise ~ from Luke 1      Reader".
LESSON = re.compile(r"^\s*(The (?:[A-Z]\w*(?: to| &)? ?){1,4})\s*(?:~|\s{2,})\s*(?:from )?(?=\S)")


def references(text):
    """["Luke 6:27-38", ...]: the Bible passages named in `text`."""
    found = []
    for ordinal, book, where in REF.findall(text):
        book = next((b for b in [*BOOKS, *ALIASES, *(b[2:] for b in BOOKS if b[0].isdigit())] if b.lower() == book.lower()))
        book = ALIASES.get(book, book)
        if ordinal:
            n = {"1": "1", "f": "1", "2": "2", "s": "2", "3": "3", "t": "3"}.get(ordinal[0].lower()) or str(len(ordinal))
            book = f"{n} {book}" if f"{n} {book}" in BOOKS else book
        if book not in BOOKS:
            continue
        where = re.sub(r"(?<=\d)\.(?=\d)", ":", re.sub(r"\s+", "", NUMBERS.get(where.lower(), where))).replace("–", "-").replace("&", " & ")
        name = "Psalm" if book == "Psalms" and where and "&" not in where else book
        found.append(f"{name} {where}".strip())
    return found


def book_of(ref):
    return next((b for b in sorted(BOOKS, key=len, reverse=True) if ref.startswith(b) or b == "Psalms" and ref.startswith("Psalm ")), None)


def readings_from(text, items):
    """The scripture readings: [{t: "Luke 2:8-20", b: "Luke", who: "Doug Hart"}].

    In a service of lessons each also has its name in "n", and in "next" the
    position in `items` of the music that answers it."""
    lines = [l for l in text.split("\n") if l.strip()]
    lines = lines[:next((i for i, l in enumerate(lines) if MUSIC_NOTES.match(l)), len(lines))]
    out = []

    def add(cols, **more):
        refs = [r for c in cols for r in references(c)]
        who = [c for c in cols if not references(c) and not re.match(r"(?i)&$|(?:from |the story|the pentecost)", c)]
        for ref in refs:
            if (ref, more.get("n")) not in ((r["t"], r.get("n")) for r in out):
                out.append({"t": ref, "b": book_of(ref), **({"who": who[-1]} if who else {}), **more})

    at = next((i for i, l in enumerate(lines) if READING.match(l)), None)
    if at is not None:
        cols = split_columns(READING.sub("", lines[at], count=1))
        # The first column is the rest of the heading unless it names the passage.
        cols = cols if references(cols[0] if cols else "") else cols[1:]
        for l in lines[at + 1:at + 4]:
            if references(" ".join(cols)) or not re.match(r"(?i)\s*(?:from|the gospel|the story|(?:a|the) reading)\b", l):
                break
            cols += split_columns(l)
        add(cols)
        return out
    lessons = [i for i, l in enumerate(lines) if LESSON.match(l) and references(l)]
    if len(lessons) > 2:
        for i in lessons:
            before = len(norm(" ".join(lines[:i])))
            whole = norm(" ".join(lines))
            follow = [n for n, it in enumerate(items) if len(norm(it["t"])) > 4 and whole.find(norm(it["t"]), before) >= 0]
            nxt = min(follow, key=lambda n: whole.find(norm(items[n]["t"]), before), default=None)
            add(split_columns(re.sub(r"\s*~\s*", "    ", lines[i]))[1:],
                n=squash(LESSON.match(lines[i])[1]), **({"next": nxt} if nxt is not None else {}))
    return out


def time_readings(readings, items, chapters, guess, typical):
    """Give each reading a moment. The booth marks the whole section of prayers
    and readings, not the reading, so all of these are estimates."""
    j = next((j for j, (_, l) in enumerate(chapters) if re.match(SLOTS["reading"], l, re.I)), None)
    for r in readings:
        n = r.get("next")
        if n is not None and "s" in items[n]:
            # Lessons take about two minutes, and come after the piece before them.
            r["s"] = max(items[n]["s"] - 120, items[n - 1].get("s", 0) if n else 0)
        elif j is not None and j + 1 < len(chapters):
            r["s"] = round(chapters[j][0] + READ_AT * (chapters[j + 1][0] - chapters[j][0]))
        elif "reading" in guess:
            r["s"] = guess["reading"]
        if "s" in r:
            r["a"] = 1


def title_key(text):
    """For comparing titles: no quotes, "Reprise" or bracketed asides."""
    return re.sub(r"\b(?:reprise|excerpt)\b", "", norm(re.sub(r"\([^)]*\)", "", text) or text)).strip()


def correct(key, items, sermon, fixes):
    """Apply archive/corrections.json to one service."""
    fix = fixes["services"].get(key, {})
    unused = set(fix.get("fix", {})) | set(fix.get("drop", []))
    out, medley = [], None
    for it in items:
        t = it["t"]
        if t in fix.get("drop", []) or (fix.get("dropre") and re.search(fix["dropre"], t)):
            unused.discard(t)
            continue
        if re.fullmatch(r"(?i)new organ sounds:?", t) or re.match(r"(?:Violone Bass|Tower Bells|Snare Drum|Vox Humana|Vogelgesang|French Horn), ", t):
            continue
        # A medley's lines of tune names are one piece.
        if fix.get("medley") and it["k"] == "prelude" and "," in t and mostly_caps(t):
            if medley is None:
                medley = {"k": "prelude", "t": fix["medley"], "note": "", "who": it.get("who", "")}
                out.append(medley)
            medley["note"] = (medley["note"] + ", " + t + (", " + it["by"] if it.get("by") else "")).strip(", ")
            continue
        if fix.get("medley") and t.rstrip(":") == fix["medley"]:
            continue
        if t in fix.get("fix", {}):
            unused.discard(t)
            it = {k: v for k, v in {**it, **fix["fix"][t]}.items() if v}
        it["t"] = it["t"].rstrip(": ")
        out.append(it)
    for new in fix.get("add", []):
        new = dict(new)
        after = new.pop("after")
        at = next((i for i, it in enumerate(out) if it["t"] == after), None)
        if at is None:
            unused.add(after)
        else:
            out.insert(at + 1, new)
    if unused:
        print(f"{key}: corrections that match nothing: {sorted(unused)}", file=sys.stderr)
    if fix.get("sermon"):
        sermon = {**(sermon or {"by": ""}), **fix["sermon"]}
    if sermon:
        sermon["by"] = preacher(sermon["by"])
    for it in out:
        if it["k"] == "hymn":
            it["t"] = fixes["hymns"].get(it["t"].replace("’", "'"), fixes["hymns"].get(it["t"], it["t"]))
            tune = it.get("tune", "").replace("’", "'")
            tune = fixes["tunes"].get(tune, tune)
            it.pop("tune", None)
            if tune:
                it["tune"] = tune
    return out, sermon


def preacher(by):
    names = {"Fregin": "Rev. Laura Vail Fregin", "Lehman": "Rev. Michael Lehman", "Tanaka Pack": "Rev. Chad Tanaka Pack"}
    found = [full for last, full in names.items() if last in by]
    extra = [p for p in re.split(r"\s*&\s*", by) if p and not any(last in p for last in names)]
    return " & ".join(found + extra)


NOT_A_COMPOSER = re.compile(r"(?i)^(?:traditional|trad|spiritual|negro|anonymous|gregorian|german|venezuelan|south african|improvis|"
                            r"adapted|text|melody|24$|ido$|and |yoruba|indigenous|inspired|from |the first|many and|carol of|after|"
                            r"music|words|grand crash|labor movement|farm worker|christina rossetti|columcille|setting by|guest|for organ|original|spanish|afro|african|when bach|text$)")


def composers(by, aliases):
    """The people to index a piece under: composers and arrangers, not poets."""
    by = re.sub(r"(?i)[;,]?\s*(?:text|words|lyrics)(?: by)?:.*?(?=, arr|; arr|$)", "", by)
    by = re.sub(r"(?i),?\s*(?:adapted|arranged)(?: for [\w ]+?)? by ", ", arr. ", by)
    by = re.sub(r"(?i),\s*adapted for .*$", "", by)
    by = re.sub(r"(?i)^composed by ", "", by)
    if by.replace(",", "") in aliases:
        return [aliases[by.replace(",", "")]]
    names = []
    for part in re.split(r",\s*|;\s*|\s+&\s+|\s+and\s+|/|\s*\barr\.?\s+", by):
        name = re.sub(r"(?i)^(?:(?:arr|attr)\b\.?|&|and\b)\s*|\s*\(.*\)$|\s\d{1,2}:\d{2}$", "", squash(part)).strip(" .,&")
        if name.isupper() and len(name) > 6:
            name = nice_name(name)
        name = aliases.get(name, name)
        name = re.sub(r"^Dr\. ", "", name)
        name = aliases.get(name, name)
        if len(name) > 3 and " " in name + (" " if name in ("Sia", "Ejae", "Prince", "Kassía") else "") and not NOT_A_COMPOSER.search(name) and name not in names:
            names.append(name)
    return names


# --- Moments in the livestream -------------------------------------------------

# How far into the section of prayers and readings the reading comes: after the
# Lord's Prayer, Gloria and Passing of the Peace, before the silence and candles.
READ_AT = .42

# A stream whose booth operator marked every piece has at least this many chapters.
FULL = 15

SLOTS = {"welcome": r"Welcome|Sunday Service", "sermon": r"Sermon|Homily|Message|Christmas Reflection",
         "postlude": r"(?:Organ )?Postlude", "prelude": r"Organ Prelude", "offertory": r"Offertory", "introit": r"Introit",
         "anthem": r"Meditation Anthem", "response": r"Choral Response",
         "reading": r"Prayers, Readings",
         "hymn1": r"(?:Advent |Lenten )?Hymn of", "hymn2": r"(?:Advent |Lenten )?Hymn for"}


def slots_of(items, sermon):
    """Which slot each item fills, by position; None for the ones in between."""
    slots = []
    hymns = [i for i, it in enumerate(items) if it["k"] == "hymn"]
    for i, it in enumerate(items):
        if it["k"] == "hymn":
            slot = "hymn1" if i == hymns[0] and (len(hymns) > 1 or i < len(items) / 2) else "hymn2" if i == hymns[-1] else None
        elif it["k"] in ("introit", "anthem", "offertory", "response", "postlude"):
            slot = it["k"] if it["k"] not in slots else None
            # On Christmas Eve responses answer the lessons, long before the offertory.
            later = {"response": "offertory", "introit": "hymn"}.get(slot)
            if later and any(o["k"] == later for o in items[i:]) and not (later == "hymn" and any(o["k"] == "hymn" for o in items[:i])):
                slot = None
        else:
            slot = None
        slots.append(slot)
    return slots


def label_match(item, label):
    a, b = title_key(item["t"]), norm(label)
    if len(a) >= 3 and f" {a} " in f" {b} ":
        return 1.0
    parts = [norm(p) for p in re.split(r"\s+-\s+", label)] + [b]
    return max(SequenceMatcher(None, a, p).ratio() for p in parts)


def exact_times(items, sermon, chapters):
    """Seconds for the items the livestream's own chapters name, in order."""
    times, last = {}, -1
    for i, it in enumerate(items):
        best = None
        for j, (sec, label) in enumerate(chapters):
            if j < last or j in times.values():
                continue
            if ("reprise" in label.lower()) != ("reprise" in it["t"].lower()) and it["k"] == "postlude" and not label.lower().startswith(("post", "organ post")):
                continue
            score = label_match(it, label)
            if score >= .72 and (best is None or score > best[0] + .05):
                best = (score, j)
        if best:
            times[i] = best[1]
            last = best[1]
    slots = slots_of(items, sermon)
    for i, it in enumerate(items):
        if i not in times and slots[i]:
            j = next((j for j, (_, l) in enumerate(chapters) if re.match(SLOTS[slots[i]], l, re.I) and j not in times.values()), None)
            if j is not None:
                times[i] = j
    out = {i: chapters[j][0] for i, j in times.items()}
    if chapters and not any(items[i]["k"] == "prelude" for i in out):
        first = next((t for t, l in chapters if re.match(SLOTS["prelude"], l, re.I)), None)
        i = next((i for i, it in enumerate(items) if it["k"] == "prelude"), None)
        if first is not None and i is not None:
            out[i] = first
    return out


HEADED = (("introit", r"Introit"), ("anthem", r"(?:Meditation )?Anthem"), ("offertory", r"Offertory(?! Prayer)"),
          ("response", r"Choral Response"), ("gift", r"Musical Gift|Special Music"),
          ("hymn", r"(?:[\w ]+ )?Hymn (?:of|for)[\w ]*|Processional"), ("postlude", r"(?:Organ )?Postlude"))


def fill_from_chapters(items, sermon, chapters):
    """Add what the OW's layout hid from pieces_from.

    The booth's chapters ("Introit - Title - Composer - Performers") come from
    the same script, already read by Tech-Info's worship_scripts_checker, so
    nothing has to be read again. Only a kind that is missing altogether is
    added; otherwise the OW's own wording stands."""
    def piece(kind, parts):
        if len(parts) > 1 and parts[1].lower() == "reprise":
            parts = [f"{parts[0]} - {parts[1]}", *parts[2:]]
        it = {"k": kind, "t": parts[0]}
        if kind != "hymn" and len(parts) > 1:
            # "Shawn Kirchner, Cathedral Choir, John West, Piano": who wrote it, then who played it.
            names = parts[1].split(", ")
            n = next((n for n, name in enumerate(names) if PLAYERS.search(name)), len(names))
            if n < len(names) and re.match(r"(?:Dr\.|[A-Z]\w+ [A-Z]\w+$)", names[n - 1]) and not re.search(r"Choir|Laude|Ringers|Quartet", names[n]) and n > 1:
                n -= 1
            it["by"], who = ", ".join(names[:n]), names[n:] + parts[2:]
            if who: it["who"] = ", ".join(who)
        return {k: v for k, v in it.items() if v}

    if len(chapters) < FULL:
        return items, sermon, []
    have, new, started = {it["k"] for it in items}, [], False
    hymns, times = sum(it["k"] == "hymn" for it in items), exact_times(items, sermon, chapters)
    for sec, label in chapters:
        parts = [p for p in re.split(r"\s+[-–]\s+", label) if p]
        started |= bool(re.match(r"Welcome|Sunday Service", label, re.I))
        if re.match(SLOTS["sermon"], label, re.I):
            if not (sermon and sermon["t"]) and len(parts) > 1:
                sermon = {"t": " - ".join(parts[1:-1]) if len(parts) > 2 else parts[1],
                          "by": preacher(parts[-1]) if len(parts) > 2 else (sermon or {}).get("by", "")}
            continue
        kind = next((k for k, pattern in HEADED if re.fullmatch(pattern, parts[0], re.I)), None)
        if kind and len(parts) > 1:
            missing = hymns < 2 if kind == "hymn" else kind not in have
            parts = parts[1:]
        else:
            kind = "prelude"
            missing = "prelude" not in have and not started and len(parts) > 1
            if re.match(r"Organ Prelude", parts[0], re.I): parts = parts[1:]
        if missing and parts and not ("," in parts[0] and PLAYERS.search(parts[0])) and sec not in times.values():
            new.append((sec, piece(kind, parts)))
    if new:
        for sec, it in new:
            at = next((i for i, old in enumerate(items) if times.get(i, -1) > sec), len(items))
            items.insert(at, it)
            times = {i + (i >= at): t for i, t in times.items()}
            times[at] = sec
    return items, sermon, [it["t"] for _, it in new]


def chapter_at(chapters, slot):
    return next((t for t, l in chapters if re.match(SLOTS[slot], l, re.I)), None)


def typical_times(services):
    """Median second of each slot over the services whose chapters name everything."""
    found = {s: [] for s in SLOTS}
    for s in services:
        for slot in SLOTS:
            t = chapter_at(s["chapters"], slot)
            if t is not None:
                found[slot].append(t)
    return {slot: sorted(v)[len(v) // 2] for slot, v in found.items() if v}


def estimate(items, sermon_after, typical, anchors):
    """{item index: second}: a typical service, stretched to fit the known times.

    anchors: {slot or item index: second}. sermon_after: items before the sermon."""
    slots = slots_of(items, True)
    base = {i: typical[s] for i, s in enumerate(slots) if s}
    preludes = [i for i, it in enumerate(items) if it["k"] == "prelude"]
    room = typical["welcome"] - 120 - typical["prelude"]
    for n, i in enumerate(preludes):
        base[i] = typical["prelude"] + room * n / max(len(preludes), 1)
    # Everything else sits evenly between its neighbours, the sermon included.
    marks = [("i", i) for i in range(len(items))]
    marks.insert(sermon_after, ("s", None))
    where = [typical["sermon"] if k == "s" else base.get(i) for k, i in marks]
    n = 0
    while n < len(where):
        if where[n] is None:
            end = next((m for m in range(n, len(where)) if where[m] is not None), None)
            lo = where[n - 1] if n else typical["welcome"]
            hi = where[end] if end is not None else typical["postlude"] + 300
            if lo == typical["sermon"]:
                lo += 15 * 60
            for m in range(n, end if end is not None else len(where)):
                where[m] = lo + max(hi - lo, 0) * (m - n + 1) / ((end if end is not None else len(where)) - n + 1)
            n = end or len(where)
        n += 1
    base = {i: w for (k, i), w in zip(marks, where) if k == "i"}
    points = sorted({(typical[a] if isinstance(a, str) else base[a]): t for a, t in anchors.items()}.items())
    points = [p for n, p in enumerate(points) if n == 0 or p[1] > points[n - 1][1]]

    def warp(x):
        if not points:
            return x
        if x <= points[0][0]:
            return x + points[0][1] - points[0][0]
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            if x <= x1:
                return y0 + (x - x0) * (y1 - y0) / (x1 - x0)
        return x + points[-1][1] - points[-1][0]

    if "reading" in typical:
        base["reading"] = typical["reading"] + READ_AT * (typical["anthem"] - typical["reading"])
    return {i: max(0, round(warp(x))) for i, x in base.items()}


def measure(full, typical_of):
    """How far estimates land from the truth, leaving each service out in turn."""
    result = {}
    for level, slots in (("part", ("prelude", "welcome", "sermon", "postlude")), ("none", ())):
        errors = {}
        for s in full:
            typical = typical_of([o for o in full if o is not s])
            anchors = {x: chapter_at(s["chapters"], x) for x in slots}
            guess = estimate(s["m"], s["split"], typical, {k: v for k, v in anchors.items() if v is not None})
            for i, truth in s["exact"].items():
                errors.setdefault("prelude" if s["m"][i]["k"] == "prelude" else "service", []).append(abs(guess[i] - truth))
            if not slots:
                t = chapter_at(s["chapters"], "sermon")
                if t is not None:
                    errors.setdefault("sermon", []).append(abs(typical["sermon"] - t))
        result[level] = {k: {"half": sorted(v)[len(v) // 2], "most": sorted(v)[int(len(v) * .9)], "n": len(v)} for k, v in errors.items()}
    return result


def read_pdf(job):
    key, path = job
    import logging
    logging.disable(logging.CRITICAL)
    import pypdf
    try:
        return key, "\n".join(p.extract_text() or "" for p in pypdf.PdfReader(path).pages)
    except Exception as e:  # One bad upload must not hold up every other service.
        print(f"CHECK {key}: could not read {path.name}: {e}")
        return key, ""


def iso(key):
    p = key.split("-")
    return f"20{int(p[2]):02}-{int(p[0]):02}-{int(p[1]):02}"


def hour(key):
    m = re.search(r"-(\d{1,2}?)(\d{2})?(am|pm)$", key)
    return (int(m[1]) % 12 + (12 if m[3] == "pm" else 0)) * 100 + int(m[2] or 0) if m else 1030


def theme(text, stream):
    """The service's name, from its stream title or the OW's cover."""
    if stream and "||" in stream:
        return " · ".join(squash(p) for p in stream.split("||"))
    lines = []
    for l in text.split("\n")[:40]:
        s = squash(l)
        if re.search(r"(?i)\b20\d\d\b|commonwealth|telephone", s): break
        if s: lines.append(s)
    cover = " · ".join(lines[:3]).replace(": · ", ": ").replace("~ · ", "~ ")
    return cover if 3 < len(cover) < 130 else squash(re.sub(r"(?i)sunday prelude-concert & service:.*", "Sunday service", stream or "Sunday service"))


def load(name, default=None):
    path = ROOT / name
    return json.loads(path.read_text()) if path.exists() else default


def main():
    fixes = load("archive/corrections.json")
    index = {k: v for k, v in load("OWs/index.json").items() if not re.search(fixes["private"], k)}
    streams, sermons = load("service_streams.json", {}), load("sermon_videos.json", {})
    songs, found = load("song_videos.json", {}), load("song_times.json", {})
    with ProcessPoolExecutor() as pool:
        texts = dict(pool.map(read_pdf, [(k, ROOT / "OWs" / v["filename"]) for k, v in index.items()]))

    services = []
    for key in sorted(index, key=lambda k: (iso(k), hour(k))):
        items, sermon = pieces_from(texts[key])
        items, sermon = correct(key, items, sermon, fixes)
        # Two streams on one day: archive/corrections.json says which is the service.
        prefer = fixes["services"].get(key, {}).get("stream")
        stream = next(iter(sorted(streams.get(key) or [], key=lambda v: v["id"] != prefer)), None)
        items, sermon, added = fill_from_chapters(items, sermon, stream["chapters"] if stream else [])
        if added:
            print(f"{key}: from the stream's chapters: {added}")
        for it in items:
            if it.get("by"):
                it["c"] = composers(it["by"], fixes["composers"])
        named = fixes["services"].get(key, {}).get("readings")
        readings = readings_from(texts[key], items)
        if named:
            reader = {"who": readings[0]["who"]} if readings and "who" in readings[0] else {}
            readings = [{"b": book_of(r["t"]), **reader, **r} for r in named]
        # The sermon comes just before the offertory; pieces are placed around it.
        split = next((i for i, it in enumerate(items) if it["k"] == "offertory"), len(items))
        s = {"key": key, "date": iso(key), "hour": hour(key), "m": items, "sermon": sermon, "split": split, "r": readings,
             "chapters": stream["chapters"] if stream else [],
             "y": stream["id"] if stream else None,
             "title": theme(texts[key], stream and stream["title"])}
        s["exact"] = exact_times(items, sermon, s["chapters"])
        services.append(s)

    full = [s for s in services if len(s["chapters"]) >= FULL]
    accuracy = measure(full, typical_times)
    typical = typical_times(full)
    out = []
    for s in services:
        known = found.get(s["key"], {})
        level = "full" if s in full else "part" if s["exact"] or s["chapters"] else "none"
        anchors = {x: chapter_at(s["chapters"], x) for x in ("prelude", "welcome", "sermon")}
        anchors = {k: v for k, v in anchors.items() if v is not None}
        anchors.update({i: t for i, t in s["exact"].items() if s["m"][i]["k"] != "prelude" or "prelude" not in anchors})
        # A time read from the screen also steadies the estimates around it.
        anchors.update({i: known[it["t"]] for i, it in enumerate(s["m"]) if it["t"] in known and i not in s["exact"]})
        if "sermon" in known:
            anchors.setdefault("sermon", known["sermon"])
        guess = estimate(s["m"], s["split"], typical, anchors) if s["y"] else {}
        for i, it in enumerate(s["m"]):
            for v in songs.get(s["key"], []):
                a, b = title_key(it["t"]), title_key(re.split(r"\s+(?:by|from)\s|,\s|\s[-–|]\s", v["title"])[0])
                if a and b and (a == b or (min(len(a), len(b)) > 8 and (a in b or b in a)) or SequenceMatcher(None, a, b).ratio() > .85):
                    it["v"] = v["id"]
            if not s["y"]:
                continue
            if i in s["exact"]:
                it["s"] = s["exact"][i]
            elif str(it["t"]) in known:
                it["s"] = known[it["t"]]
            else:
                it["s"], it["a"] = guess[i], 1
        if s["sermon"]:
            t = chapter_at(s["chapters"], "sermon")
            if s["y"]:
                s["sermon"]["s"] = t if t is not None else known.get("sermon", round(typical["sermon"]))
                if t is None and "sermon" not in known:
                    s["sermon"]["a"] = 1
            video = (sermons.get(s["key"]) or [None])[0]
            if video:
                s["sermon"]["v"] = video["id"]
        # Where the page lists the readings: "at" is the piece each comes before.
        before_anthem = next((i for i, it in enumerate(s["m"]) if it["k"] == "anthem"), s["split"])
        row = {"k": s["key"], "d": s["date"], "h": s["hour"], "t": s["title"], "pdf": index[s["key"]]["url"], "lvl": level,
               "m": s["m"]}
        if s["y"]:
            row["y"] = s["y"]
            time_readings(s["r"], s["m"], s["chapters"], guess, typical)
            if "reading" in known and s["r"]:
                s["r"][0]["s"] = known["reading"]
                s["r"][0].pop("a", None)
        for r in s["r"]:
            r["at"] = r.pop("next", before_anthem)
        if s["r"]: row["r"] = s["r"]
        if s["sermon"]: row["sermon"] = s["sermon"]
        out.append(row)

    # One spelling and one key per piece, so the page can gather its performances.
    spellings = {}
    for r in out:
        for it in r["m"]:
            it["id"] = "hymn " + norm(it["t"]) if it["k"] == "hymn" else f"{title_key(it['t'])} {(it.get('c') or [''])[0]}".strip()
            spellings.setdefault(it["id"], []).append(it["t"])
    for r in out:
        for it in r["m"]:
            if it["k"] == "hymn":
                same = spellings[it["id"]]
                it["t"] = max(same, key=lambda t: (same.count(t), t))

    out.sort(key=lambda r: (r["d"], r["h"]), reverse=True)
    if len(out) < len((load("archive/data.json") or {"services": []})["services"]) - 5:
        sys.exit("Several services would disappear from the archive; leaving it as it is.")
    dump = lambda name, value: (ROOT / "archive" / name).write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")
    dump("data.json", {"accuracy": accuracy, "services": out})
    dump("text.json", {k: squash(t) for k, t in texts.items()})
    placed = [it for r in out for it in r["m"] if "s" in it]
    print(f"{len(out)} services, {sum(len(r.get('r', [])) for r in out)} readings, {sum(len(r['m']) for r in out)} pieces; {sum('a' not in i for i in placed)} timed exactly, "
          f"{sum('a' in i for i in placed)} estimated\naccuracy {json.dumps(accuracy)}")
    # Anything the newest services seem to be missing, for the job summary.
    streamed = [r for r in out if "y" in r]
    for r in streamed[:3]:
        kinds, n = [it["k"] for it in r["m"]], sum("a" in it for it in r["m"])
        problems = ([f"only {kinds.count('hymn')} hymns found"] if kinds.count("hymn") < 2 else []) \
            + ([] if r.get("sermon", {}).get("t") else ["no sermon title found"]) \
            + ([] if r.get("r") else ["no scripture reading found"]) \
            + [f"the Order of Worship gives no verses for {x['t']}" for x in r.get("r", []) if ":" not in x["t"] and "Psalm " not in x["t"]] \
            + ([f"no timestamp for {n} of {len(kinds)} pieces"] if n else [])
        if problems:
            print(f"CHECK {r['k']}: {'; '.join(problems)}")


if __name__ == "__main__":
    main()
