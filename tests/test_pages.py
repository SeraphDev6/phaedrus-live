import re

import pytest

from phaedrus.config import Settings
from phaedrus.web import pages


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,
        public_base_url="https://phaedrus.test",
        twilio_phone_number="+18885550123",
    )


def test_number_reads_the_way_people_say_it():
    assert pages.spoken_number("+18885550123") == "(888) 555-0123"
    assert pages.spoken_number("+442071234567") == "+442071234567"


def test_home_gives_the_number_the_source_and_how_to_delete(settings):
    html = pages.home(settings)
    assert 'href="tel:+18885550123"' in html
    assert "(888) 555-0123" in html
    assert settings.source_url in html
    assert f"mailto:{settings.contact_email}" in html
    assert "To delete it all" in html


@pytest.mark.parametrize("page", [pages.home, pages.terms])
def test_texting_terms_carriers_look_for_are_stated(settings, page):
    html = page(settings)
    for phrase in ("STOP", "HELP", "Message and data rates may apply", "per lesson"):
        assert phrase in html


def test_privacy_promises_numbers_are_not_shared_for_marketing(settings):
    html = pages.privacy(settings)
    assert "No mobile information will be shared with third parties" in html
    assert "do not keep recordings" in html


def test_pages_stand_without_a_number(settings):
    settings.twilio_phone_number = ""
    assert "tel:" not in pages.home(settings)


def test_settings_are_escaped(settings):
    settings.operator_name = "A & <B>"
    assert "A &amp; &lt;B&gt;" in pages.terms(settings)
    assert "<B>" not in pages.terms(settings)


def test_static_site_has_no_dead_links(settings, tmp_path):
    written = pages.build(settings, tmp_path)
    assert (tmp_path / "CNAME").read_text() == "phaedrus.live\n"
    for file in written:
        if file.suffix != ".html":
            continue
        for href in re.findall(r'href="([^"]+)"', file.read_text()):
            if not href.startswith("/"):
                assert href.startswith(("https://", "mailto:", "tel:")), href
                continue
            target = tmp_path / href.split("#")[0].strip("/") / "index.html"
            assert target.exists(), f"{file.name} links to {href}, which is not built"
