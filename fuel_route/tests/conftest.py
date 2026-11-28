import pytest
import responses
from django.core.cache import cache


@pytest.fixture(autouse=True)
def http():
    """Every test runs with HTTP mocked; an unregistered request fails instead of going out."""
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


@pytest.fixture(autouse=True)
def isolated_cache(settings):
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
    cache.clear()
    yield
    cache.clear()
