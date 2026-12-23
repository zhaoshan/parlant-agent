"""Web Widget 域名白名单与会话令牌验收测试（规格：docs/specs/web-widget-origin-whitelist.md）。"""

import hashlib
import hmac

from app.routers.widget import _make_token, _origin_allowed


def test_exact_host_match_ignores_scheme_port_path__AC_WIDGET_01() -> None:
    assert _origin_allowed("https://Biz.Example.com:443/some/path", ["biz.example.com"]) is True
    assert _origin_allowed("http://biz.example.com:8080", ["  BIZ.EXAMPLE.COM  "]) is True
    assert _origin_allowed("https://biz.example.com", ["other.com", "biz.example.com"]) is True


def test_wildcard_suffix_match_and_spoofing__AC_WIDGET_02() -> None:
    allowed = ["*.example.com"]
    assert _origin_allowed("https://a.example.com", allowed) is True
    assert _origin_allowed("https://a.b.example.com", allowed) is True
    # 通配条目的 apex 本身也允许（host == suffix）
    assert _origin_allowed("https://example.com", allowed) is True
    # 欺骗域名不得命中
    assert _origin_allowed("https://notexample.com", allowed) is False
    assert _origin_allowed("https://example.com.evil.com", allowed) is False


def test_empty_whitelist_allows_any_origin__AC_WIDGET_03() -> None:
    assert _origin_allowed(None, []) is True
    assert _origin_allowed("https://anything.test", []) is True
    assert _origin_allowed("", []) is True


def test_missing_origin_denied_when_whitelist_non_empty__AC_WIDGET_04() -> None:
    allowed = ["biz.example.com"]
    assert _origin_allowed(None, allowed) is False
    assert _origin_allowed("", allowed) is False


def test_mismatch_malformed_and_blank_entries_denied__AC_WIDGET_05() -> None:
    allowed = ["biz.example.com"]
    assert _origin_allowed("https://other.example.com", allowed) is False
    # 无法解析出 hostname 的 Origin
    assert _origin_allowed("null", allowed) is False
    assert _origin_allowed("not a url", allowed) is False
    # 白名单条目全为空白：列表非空但无有效条目，必须拒绝
    assert _origin_allowed("https://biz.example.com", ["", "   "]) is False


def test_make_token_deterministic_hmac__AC_WIDGET_06() -> None:
    token = _make_token("secret", "sess_1")
    expected = hmac.new(b"secret", b"sess_1", hashlib.sha256).hexdigest()[:32]
    assert token == expected
    assert len(token) == 32
    assert token == _make_token("secret", "sess_1")  # 确定性
    assert token != _make_token("other-secret", "sess_1")
    assert token != _make_token("secret", "sess_2")
