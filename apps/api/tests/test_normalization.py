from app.services.normalization import dedupe_phones, make_dedupe_key, normalize_domain, normalize_phone


def test_duplicate_phone_formats_are_removed():
    values = ["(281) 985-5129", "281-985-5129", "+1 281 985 5129", "(281) 502-2062"]
    assert dedupe_phones(values, default_region="US") == [
        "(281) 985-5129",
        "(281) 502-2062",
    ]


def test_phone_extensions_do_not_change_comparison_key():
    assert normalize_phone("+1 (212) 555-0199 ext. 42") == normalize_phone("12125550199")


def test_domain_normalization():
    assert normalize_domain("https://www.Example.com/about") == "example.com"
    assert normalize_domain("example.com") == "example.com"


def test_dedupe_prefers_domain():
    assert make_dedupe_key("Alpha LLC", "https://alpha.example", "Houston") == "domain:alpha.example"
