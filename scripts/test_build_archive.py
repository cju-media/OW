"""python -m unittest discover scripts"""
import unittest

import build_archive as b

CHAPTERS = [[0, "Announcements"], [301, "Organ Prelude-Concert - Noel - Henri Mulet - John West, Guest Organist"],
            [500, "Vic 1 - Christoph Bull - John West, Guest Organist"], [2349, "Welcome - Rev. Michael Lehman"],
            [2562, "Hymn of Gathering - My Soul Gives Glory"], [2745, "Prayers of Awareness - Rev. Lehman"],
            [2798, "Introit - Carol of the Bells - Traditional, arr. Fukuda - Youth Choir"], [2962, "Prayers, Readings, Meditations"],
            [4016, "Meditation Anthem - Bogoroditse Devo - Sergei Rachmaninoff - Laude"],
            [4248, "Sermon - The Door of Love - Rev. Laura Vail Fregin"], [5235, "Offering Prayers"],
            [5345, "Offertory - One Sweet Little Baby - Shawn Kirchner, Cathedral Choir, John West, Piano"],
            [5774, "Life of The Church"], [6694, "Choral Response - Carol of the Bells - Reprise - arr. Jerry W - Ringers"],
            [6823, "Hymn for the Journey - O Come, O Come, Emmanuel"], [7002, "Postlude - Hark! - Don Hustad - John West"]]

OW = """
Organ Prelude Concert            John West, Guest Organist
Noel     Henri Mulet

*Hymn of Gathering     My Soul Gives Glory     MORNING SONG
*Introit     \u201cCarol of the Bells\u201d     TRADITIONAL, arr. FUKUDA
Youth Choir

Sermon     The Door of Love     Rev. Fregin
Offertory     \u201cOne Sweet Little Baby\u201d     SHAWN KIRCHNER
Cathedral Choir

*Hymn for the Journey     O Come, O Come, Emmanuel     VENI EMMANUEL
"""


class ArchiveTest(unittest.TestCase):
    def test_reads_an_order_of_worship(self):
        items, sermon = b.pieces_from(OW)
        self.assertEqual([(i["k"], i["t"]) for i in items], [
            ("prelude", "Noel"), ("hymn", "My Soul Gives Glory"), ("introit", "Carol of the Bells"),
            ("offertory", "One Sweet Little Baby"), ("hymn", "O Come, O Come, Emmanuel")])
        self.assertEqual(items[3]["by"], "Shawn Kirchner")
        self.assertEqual(sermon["t"], "The Door of Love")

    def test_chapters_time_every_piece_and_fill_the_gaps(self):
        items, sermon = b.pieces_from(OW)
        items, sermon, added = b.fill_from_chapters(items, sermon, CHAPTERS)
        self.assertEqual(added, ["Bogoroditse Devo", "Carol of the Bells - Reprise", "Hark!"])
        times = b.exact_times(items, sermon, CHAPTERS)
        self.assertEqual([times[i] for i in range(len(items))], [301, 2562, 2798, 4016, 5345, 6694, 6823, 7002])

    def test_a_service_is_built_from_chapters_when_the_pdf_cannot_be_read(self):
        items, sermon, _ = b.fill_from_chapters([], None, CHAPTERS)
        self.assertEqual(len(items), 9)
        self.assertEqual(sermon, {"t": "The Door of Love", "by": "Rev. Laura Vail Fregin"})
        offertory = next(i for i in items if i["k"] == "offertory")
        self.assertEqual((offertory["by"], offertory["who"]), ("Shawn Kirchner", "Cathedral Choir, John West, Piano"))

    def test_composers_are_people_in_one_spelling(self):
        self.assertEqual(b.composers("J.S. Bach, arr. Andrea Ramsey", {"J.S. Bach": "Johann Sebastian Bach"}),
                         ["Johann Sebastian Bach", "Andrea Ramsey"])
        self.assertEqual(b.composers("Paul John Rudoi, text: Hafiz", {}), ["Paul John Rudoi"])


if __name__ == "__main__":
    unittest.main()
