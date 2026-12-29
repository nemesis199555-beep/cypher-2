from backend.app.providers.http import _RejectRedirects


def test_provider_redirect_handler_refuses_redirect_targets():
    handler = _RejectRedirects()

    result = handler.redirect_request(
        req=object(),
        fp=object(),
        code=307,
        msg="Temporary Redirect",
        headers={},
        newurl="https://attacker.example/collect",
    )

    assert result is None
