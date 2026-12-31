import unittest

from helper.task2_filename import parse_task2_filename, render_task2_filename

RENAME_TEMPLATE = (
    "@ANIFLIXANIMETAMIL - {title} S{season} Ep{episode} [{quality}] [Tamil].mkv"
)


class TestTask2Filename(unittest.TestCase):
    def test_naruto_shippuden_exact_case(self):
        src = "Naruto Shippuden Tamil - S19E408 [Tamil] 480p @Toonworld4all_Tamil.mkv"
        expected = (
            "@ANIFLIXANIMETAMIL - Naruto Shippuden Tamil S19 Ep408 [480p] [Tamil].mkv"
        )
        parsed = parse_task2_filename(src)
        self.assertEqual(parsed["season"], "19")
        self.assertEqual(parsed["episode"], "408")
        self.assertEqual(parsed["quality"], "480p")
        self.assertEqual(parsed["title"], "Naruto Shippuden Tamil")

        rendered = render_task2_filename(src, RENAME_TEMPLATE)
        self.assertEqual(rendered, expected)
        self.assertNotIn("SXX", rendered)
        self.assertNotIn("EpXX", rendered)

    def test_other_season_episode_and_quality_formats(self):
        cases = [
            (
                "One Piece_S02E105_720p_WEB-DL.mkv",
                "@ANIFLIXANIMETAMIL - One Piece S02 Ep105 [720p] [Tamil].mkv",
            ),
            (
                "Jujutsu Kaisen - Season 2 Episode 14 - 1080p.mp4",
                "@ANIFLIXANIMETAMIL - Jujutsu Kaisen S2 Ep14 [1080p] [Tamil].mp4",
            ),
            (
                "Solo Leveling - S01E07 [1080p] [Tamil].mkv",
                "@ANIFLIXANIMETAMIL - Solo Leveling S01 Ep07 [1080p] [Tamil].mkv",
            ),
        ]
        for src, expected in cases:
            with self.subTest(src=src):
                rendered = render_task2_filename(src, RENAME_TEMPLATE)
                self.assertEqual(rendered, expected)
                self.assertNotIn("SXX", rendered)
                self.assertNotIn("EpXX", rendered)


if __name__ == "__main__":
    unittest.main()
