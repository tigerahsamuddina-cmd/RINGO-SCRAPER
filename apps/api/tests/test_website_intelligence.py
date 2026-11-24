from app.services.website_intelligence import (
    extract_pagespeed_scores,
    quality_status_from_scores,
)


def test_extract_pagespeed_scores_normalizes_lighthouse_values():
    payload = {
        "lighthouseResult": {
            "categories": {
                "performance": {"score": 0.48},
                "accessibility": {"score": 0.91},
                "best-practices": {"score": 1},
                "seo": {"score": 0.735},
            }
        }
    }

    assert extract_pagespeed_scores(payload) == {
        "performance": 48,
        "accessibility": 91,
        "best-practices": 100,
        "seo": 74,
    }


def test_missing_pagespeed_scores_do_not_create_a_false_opportunity():
    assert quality_status_from_scores({
        "performance": None,
        "accessibility": None,
        "best-practices": None,
        "seo": None,
    }) == "not_analyzed"


def test_low_lighthouse_category_score_is_an_objective_improvement_signal():
    assert quality_status_from_scores({
        "performance": 59,
        "accessibility": 95,
        "best-practices": 97,
        "seo": 88,
    }) == "needs_improvement"
    assert quality_status_from_scores({
        "performance": 60,
        "accessibility": 78,
        "best-practices": 91,
        "seo": 84,
    }) == "no_major_issue_detected"



def test_partial_lighthouse_scores_are_not_reported_as_no_major_issue():
    assert quality_status_from_scores({
        "performance": 88,
        "accessibility": 94,
        "best-practices": None,
        "seo": None,
    }) == "not_analyzed"


def test_partial_lighthouse_scan_still_flags_an_observed_low_score():
    assert quality_status_from_scores({
        "performance": 42,
        "accessibility": None,
        "best-practices": None,
        "seo": None,
    }) == "needs_improvement"
