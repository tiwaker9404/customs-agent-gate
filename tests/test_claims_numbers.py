from customs.inspectors.claims import extract_claims, numbers


def test_digits_inside_names_are_not_figures():
    assert numbers("G2 + accurate AI outreach") == set()
    assert numbers("Q3 planning on H100 clusters for B2B") == set()
    assert extract_claims("G2 + accurate AI outreach") == []


def test_real_figures_still_count():
    assert numbers("raised $40M") == {"4e+07"}
    assert numbers("3.5x growth and 1,200 customers") == {"3.5", "1200"}
    assert numbers("a 40-person team") == {"40"}
