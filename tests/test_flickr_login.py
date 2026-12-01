"""
Tests for ``nitrate.flickr_login``.
"""

from collections.abc import Iterator
import os
from typing import Any

import httpx
import pytest
import vcr
from vcr.cassette import Cassette

from nitrate.flickr_login import DEFAULT_USER_AGENT, FlickrLoginManager


@pytest.fixture
def login_manager() -> FlickrLoginManager:
    """
    Creates a basic login manager.  You can pass real OAuth credentials
    as environment variables, or it just uses dummy values.
    """
    client_id = os.environ.get("CLIENT_ID", "123")
    client_secret = os.environ.get("CLIENT_SECRET", "456")

    return FlickrLoginManager(client_id=client_id, client_secret=client_secret)


@pytest.fixture
def flickr_oauth_cassette(cassette_name: str) -> Iterator[Cassette]:
    """
    Create a vcrpy cassette that records HTTP interactions, so they
    can be replayed later.  This allows you to run the test suite
    without having any OAuth credentials (e.g. in GitHub Actions).

    This cassette will redact any OAuth-related parameters from
    requests and responses.  This ensures that we don't commit
    any real credentials to the test fixtures.
    """
    with vcr.use_cassette(
        cassette_name,
        cassette_library_dir="tests/fixtures/cassettes",
        filter_query_parameters=[
            ("oauth_consumer_key", "OAUTH_CONSUMER_KEY"),
            ("oauth_nonce", "OAUTH_NONCE"),
            ("oauth_signature", "OAUTH_SIGNATURE"),
            ("oauth_timestamp", "OAUTH_TIMESTAMP"),
            ("oauth_verifier", "OAUTH_VERIFIER"),
        ],
        filter_headers=[("authorization", "AUTHORIZATION")],
        decode_compressed_response=True,
    ) as cassette:
        yield cassette


def test_complete_login_flow(
    flickr_oauth_cassette: Cassette,
    login_manager: FlickrLoginManager,
) -> None:
    """
    This is an end-to-end test of our login flow.

    I had to use real OAuth credentials to set up this test.

    What I did:

    1.  Ran the first half of the test, up to the commented-out ``assert 0``.
        This gave me a real authorization URL I could open in Flickr.

    2.  I clicked that authorization URL, which took me to a localhost/…
        URL.  I pasted that into the callback_resp line.

    3.  I ran the entire test, with the ``assert 0`` commented out.  This did
        the token exchange with Flickr.

    4.  I redacted the secrets from the URL and the VCR cassette.

    """
    authorize_resp = login_manager.authorize(
        callback_url="http://localhost/callback", permissions="read"
    )

    print(authorize_resp)
    assert authorize_resp == {
        "request_token": {
            "oauth_callback_confirmed": "true",
            "oauth_token": "REQUEST_TOKEN",
            "oauth_token_secret": "REQUEST_TOKEN_SECRET",
        },
        "authorization_url": "https://www.flickr.com/services/oauth/authorize?perms=read&oauth_token=REQUEST_TOKEN",
    }
    # assert 0

    access_token = login_manager.get_access_token(
        authorization_resp_url="http://localhost/callback?oauth_token=OAUTH_TOKEN&oauth_verifier=OAUTH_VERIFIER",
        request_token=authorize_resp["request_token"],
    )

    assert access_token == {
        "fullname": "Alex Chan",
        "oauth_token": "ACCESS_TOKEN",
        "oauth_token_secret": "ACCESS_TOKEN_SECRET",
        "user_nsid": "199258389@N04",
        "username": "alexwlchan",
    }


@pytest.mark.parametrize(
    "user_agent, expected",
    [
        (None, DEFAULT_USER_AGENT),
        ("MyFoundationApp/2.0", "MyFoundationApp/2.0"),
    ],
)
def test_requests_use_flickrfoundation_user_agent(
    user_agent: str | None, expected: str
) -> None:
    """
    Both OAuth token requests identify themselves as the Flickr Foundation
    (or the caller's own User-Agent), never httpx, because Flickr rejects
    httpx's default User-Agent.
    """
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        """
        Record the User-Agent and reply like the Flickr endpoint that was called.
        """
        seen[request.url.path] = request.headers["User-Agent"]

        if request.url.path == "/services/oauth/request_token":
            return httpx.Response(
                200,
                text="oauth_callback_confirmed=true&oauth_token=t&oauth_token_secret=s",
            )
        else:
            return httpx.Response(
                200,
                text=(
                    "fullname=Flickr%20User&oauth_token=a&oauth_token_secret=b"
                    "&user_nsid=123456789%40N04&username=flickruser"
                ),
            )

    transport = httpx.MockTransport(handler)
    original_init = httpx.Client.__init__

    def init_with_mock_transport(self: httpx.Client, *args: Any, **kwargs: Any) -> None:
        """
        Create the client as normal, but send its requests to ``handler``.
        """
        kwargs["transport"] = transport
        original_init(self, *args, **kwargs)

    if user_agent is None:
        login_manager = FlickrLoginManager(client_id="123", client_secret="456")
    else:
        login_manager = FlickrLoginManager(
            client_id="123", client_secret="456", user_agent=user_agent
        )

    with pytest.MonkeyPatch.context() as m:
        m.setattr(httpx.Client, "__init__", init_with_mock_transport)
        authorize_resp = login_manager.authorize(
            callback_url="http://localhost/callback"
        )
        login_manager.get_access_token(
            authorization_resp_url="http://localhost/callback?oauth_token=t&oauth_verifier=v",
            request_token=authorize_resp["request_token"],
        )

    assert seen == {
        "/services/oauth/request_token": expected,
        "/services/oauth/access_token": expected,
    }
    assert DEFAULT_USER_AGENT.startswith("FlickrFoundation/")
    assert "httpx" not in DEFAULT_USER_AGENT
