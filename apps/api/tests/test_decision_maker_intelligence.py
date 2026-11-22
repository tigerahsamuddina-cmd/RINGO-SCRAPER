from app.services.decision_makers import (
    decision_maker_priority,
    merge_decision_makers,
    normalize_linkedin_profile,
    relevant_decision_makers,
)
from app.services.scoring import score_lead


def test_linkedin_profile_urls_are_canonicalized():
    assert normalize_linkedin_profile(
        "https://linkedin.com/in/Ava-Chen/?trk=profile"
    ) == "https://www.linkedin.com/in/ava-chen"

    assert normalize_linkedin_profile(
        "https://www.linkedin.com/in/ava-chen/"
    ) == "https://www.linkedin.com/in/ava-chen"


def test_same_person_from_website_and_getprospect_is_merged():
    website_person = {
        "name": "Ava Chen",
        "title": "Chief Executive Officer",
        "confidence": 0.98,
        "source": "public_company_website_jsonld",
        "source_url": "https://company.example/leadership",
    }

    getprospect_person = {
        "name": "Ava Chen",
        "title": "CEO",
        "linkedin_url": "https://linkedin.com/in/ava-chen/",
        "confidence": 0.75,
        "source_name": "GetProspect",
        "source_url": "https://getprospect.com/",
    }

    result = merge_decision_makers(
        [website_person],
        [getprospect_person],
    )

    assert len(result) == 1
    assert result[0]["confidence"] == 0.98
    assert result[0]["title"] == "Chief Executive Officer"
    assert result[0]["linkedin_url"] == (
        "https://www.linkedin.com/in/ava-chen"
    )
    assert set(result[0]["source_names"]) == {
        "public_company_website_jsonld",
        "GetProspect",
    }
    assert len(result[0]["source_urls"]) == 2


def test_different_linkedin_profiles_are_not_merged_by_name():
    first = {
        "name": "Alex Smith",
        "title": "CEO",
        "linkedin_url": "https://linkedin.com/in/alex-smith-one",
        "confidence": 0.9,
    }

    second = {
        "name": "Alex Smith",
        "title": "CEO",
        "linkedin_url": "https://linkedin.com/in/alex-smith-two",
        "confidence": 0.9,
    }

    assert len(merge_decision_makers([first, second])) == 2


def test_equivalent_titles_merge_without_linkedin():
    first = {
        "name": "Jane Doe",
        "title": "Founder and CEO",
        "confidence": 0.84,
    }

    second = {
        "name": "Jane Doe",
        "title": "Chief Executive Officer",
        "confidence": 0.98,
    }

    result = merge_decision_makers([first, second])

    assert len(result) == 1
    assert result[0]["confidence"] == 0.98


def test_same_name_with_unrelated_titles_is_not_merged():
    first = {
        "name": "John Smith",
        "title": "Chief Executive Officer",
    }

    second = {
        "name": "John Smith",
        "title": "Chief Financial Officer",
    }

    assert len(merge_decision_makers([first, second])) == 2


def test_executives_rank_above_department_managers():
    people = [
        {"name": "Sam Manager", "title": "IT Manager", "confidence": 0.99},
        {"name": "Alex Director", "title": "Sales Director", "confidence": 0.84},
        {"name": "Jane CEO", "title": "CEO", "confidence": 0.75},
    ]

    result = merge_decision_makers(people)

    assert [person["name"] for person in result] == [
        "Jane CEO",
        "Alex Director",
        "Sam Manager",
    ]


def test_preferred_title_matches_campaign_role():
    people = [
        {"name": "IT Manager", "title": "IT Manager"},
        {"name": "Chief Executive", "title": "Chief Executive Officer"},
    ]

    result = relevant_decision_makers(
        people,
        preferred_titles=["CEO"],
    )

    assert [person["name"] for person in result] == ["Chief Executive"]


def test_preferred_department_matches_relevant_leadership():
    people = [
        {"name": "Marketing Head", "title": "Head of Marketing"},
        {"name": "IT Manager", "title": "IT Manager"},
    ]

    result = relevant_decision_makers(
        people,
        preferred_departments=["marketing"],
    )

    assert [person["name"] for person in result] == ["Marketing Head"]


def test_unrelated_person_does_not_earn_decision_maker_points():
    lead = {
        "company_name": "Example HVAC",
        "website": "https://example.com",
        "phones": ["+1 713 555 0100"],
        "emails": ["sales@example-hvac.com"],
        "decision_makers": [
            {"name": "Alex Smith", "title": "Software Engineer"}
        ],
        "industry_match": True,
        "location_match": True,
        "country": "US",
    }

    score, status, notes = score_lead(
        lead,
        "HVAC",
        "Austin",
        decision_maker_titles=["CEO"],
    )

    assert score == 75
    assert status == "needs_review"
    assert any("requested role" in note for note in notes)


def test_matching_decision_maker_can_qualify_lead():
    lead = {
        "company_name": "Example HVAC",
        "website": "https://example.com",
        "phones": ["+1 713 555 0100"],
        "emails": ["sales@example-hvac.com"],
        "decision_makers": [
            {"name": "Jane Doe", "title": "Chief Executive Officer"}
        ],
        "industry_match": True,
        "location_match": True,
        "country": "US",
    }

    score, status, notes = score_lead(
        lead,
        "HVAC",
        "Austin",
        decision_maker_titles=["CEO"],
    )

    assert score == 100
    assert status == "qualified"
    assert notes == []
