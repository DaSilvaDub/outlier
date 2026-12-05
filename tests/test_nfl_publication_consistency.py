from outlier_nfl.matchup import score_consistency


def test_denver_pittsburgh_displayed_score_at_original_quotes():
    assert score_consistency(15, 20, 5.0, 37.0, "AWAY", "UNDER") == ("HOLD", "UNDER")
    assert score_consistency(15, 20, 5.0, 34.5, "AWAY", "UNDER") == ("HOLD", "HOLD")


def test_underdog_line_contradicted_by_displayed_margin():
    assert score_consistency(16, 23, 6.5, 39.0, "HOME", "OVER") == ("HOLD", "HOLD")
