from helper.task2_filename import parse_task2_filename, render_task2_filename


def test_parses_the_exact_user_example():
    fields = parse_task2_filename(
        "EP06 Boku ni Sefure ga Dekita Riyuu - 480p_Fap World.mp4"
    )
    assert fields["title"] == "Boku ni Sefure ga Dekita Riyuu"
    assert fields["season"] == "XX"
    assert fields["episode"] == "06"
    assert fields["quality"].lower() == "480p"
    assert fields["release_group"] == "Fap World"


def test_renders_saved_template_with_explicit_extension():
    result = render_task2_filename(
        "EP06 Boku ni Sefure ga Dekita Riyuu - 480p_Fap World.mp4",
        "@ANIFLIXANIMETAMIL - {title} S{season} Ep{episode} [{quality}] [Tamil].mkv",
    )
    assert result == (
        "@ANIFLIXANIMETAMIL - Boku ni Sefure ga Dekita Riyuu "
        "SXX Ep06 [480p] [Tamil].mkv"
    )


def test_preserves_source_extension_when_template_has_none():
    result = render_task2_filename("Show EP12 720p.mkv", "{title} Ep{episode} [{quality}]")
    assert result.endswith(".mkv")
    assert "Ep12" in result


def test_parses_season_and_episode_range():
    fields = parse_task2_filename("Show S02E06-07 1080p WEB-DL.mkv")
    assert fields["title"] == "Show"
    assert fields["season"] == "02"
    assert fields["episode"] == "06"
    assert fields["episode_end"] == "07"
    assert fields["quality"].lower() == "1080p"


def test_replaces_all_supported_metadata_fields():
    result = render_task2_filename(
        "Show S01E04 720p x265 Dual Audio Eng Sub GroupX.mkv",
        "{title} S{season}E{episode} [{quality}] [{codec}] [{audio}] [{subtitles}] [{release_group}].mkv",
    )
    assert "Show S01E04 [720p] [x265]" in result
    assert "Dual Audio" in result
    assert "Eng Sub" in result
    assert "GroupX" in result


def test_parses_and_renders_naruto_shippuden_tamil_exactly():
    source = (
        "Naruto Shippuden Tamil - S19E408 [Tamil] "
        "480p @Toonworld4all_Tamil.mkv"
    )
    fields = parse_task2_filename(source)

    # Keep the Tamil suffix that is genuinely part of the title, but do not
    # append the bracketed [Tamil] release/audio tag to the title again.
    assert fields["title"] == "Naruto Shippuden Tamil"
    assert fields["season"] == "19"
    assert fields["episode"] == "408"
    assert fields["quality"].lower() == "480p"

    result = render_task2_filename(
        source,
        "@ANIFLIXANIMETAMIL -  {title} S{season} Ep{episode} "
        "[{quality}] [Tamil].mkv",
    )
    assert result == (
        "@ANIFLIXANIMETAMIL - Naruto Shippuden Tamil "
        "S19 Ep408 [480p] [Tamil].mkv"
    )
