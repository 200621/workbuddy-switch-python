"""cloud_sessions 单测：短信授权流程 + 会话 CRUD（全 mock，不打真接口）。"""
import unittest
from unittest.mock import MagicMock, patch

from wbspy.cloud_sessions import (CloudConversations, _auth_fields,
                                  apply_console_fields, exchange_sms_token,
                                  refresh_console_token, send_sms)
from wbspy.document import Document


def _ok_json(payload):
    resp = MagicMock()
    resp.ok = True
    resp.headers = {"content-type": "application/json"}
    resp.json.return_value = {"code": 0, "msg": "OK", "data": payload}
    return resp


def _make_doc():
    return Document(raw={"auth": {"accessToken": "t", "refreshToken": "r",
                                  "domain": "www.codebuddy.cn"}},
                    uid="u-1", token="t", refresh_token="r")


class TestSmsAuth(unittest.TestCase):
    def test_send_sms_ok_and_fail(self):
        http = MagicMock()
        http.post.return_value = _ok_json({"expires_in": 300})
        out = send_sms("17700000000", http=http)
        self.assertTrue(out["ok"])
        http.post.return_value.ok = False
        with self.assertRaises(Exception):
            send_sms("17700000000", http=http)

    def test_exchange_returns_console_fields(self):
        http = MagicMock()
        http.post.return_value = _ok_json({
            "accessToken": "at", "refreshToken": "rt", "expiresIn": 2505600})
        fields = exchange_sms_token("17700000000", "123456", http=http)
        self.assertEqual(fields["consoleToken"], "at")
        self.assertEqual(fields["consoleRefreshToken"], "rt")
        self.assertIsNotNone(fields["consoleExpiresAt"])

    def test_apply_and_refresh(self):
        doc = _make_doc()
        fields = _auth_fields({"accessToken": "ct", "refreshToken": "crt",
                               "expiresIn": 1000})
        apply_console_fields(doc, fields)
        self.assertEqual(doc.raw["auth"]["consoleToken"], "ct")
        http = MagicMock()
        http.post.return_value = _ok_json({"accessToken": "ct2",
                                           "refreshToken": "crt2",
                                           "expiresIn": 2000})
        out = refresh_console_token(doc, http=http)
        self.assertEqual(out["consoleToken"], "ct2")
        self.assertEqual(doc.raw["auth"]["consoleToken"], "ct2")


class TestCloudConversations(unittest.TestCase):
    def _client(self, payload=None, status=200):
        http = MagicMock()
        http.request.return_value = _ok_json(payload)
        doc = _make_doc()
        apply_console_fields(doc, _auth_fields(
            {"accessToken": "ct", "refreshToken": "crt", "expiresIn": 10 ** 9}))
        return CloudConversations(doc=doc, http=http), http

    def test_batch_get_and_get(self):
        c, http = self._client({"conversations": [{"id": "c1"}], "missingIds": []})
        out = c.batch_get(["c1", "c1", ""])
        self.assertEqual(out["conversations"], [{"id": "c1"}])
        url = http.request.call_args.args[1]
        self.assertIn("/console/as/conversations/batch-get", url)
        self.assertEqual(http.request.call_args.kwargs["json"],
                         {"ids": ["c1"]})
        # 空列表不发请求
        c2, http2 = self._client()
        self.assertEqual(c2.batch_get([])["conversations"], [])
        http2.request.assert_not_called()

    def test_get_session_and_delete(self):
        c, http = self._client({"sandboxId": "s1", "token": "rt"})
        sess = c.session("c9")
        self.assertEqual(sess["sandboxId"], "s1")
        self.assertIn("/c9/session", http.request.call_args.args[1])
        c.delete("c9")
        self.assertIn("/c9/delete", http.request.call_args.args[1])

    def test_expired_token_triggers_refresh(self):
        doc = _make_doc()
        apply_console_fields(doc, _auth_fields(
            {"accessToken": "old", "refreshToken": "crt", "expiresIn": -1000}))
        http = MagicMock()
        http.post.return_value = _ok_json({"accessToken": "new",
                                           "refreshToken": "crt",
                                           "expiresIn": 10 ** 9})
        http.request.return_value = _ok_json({"id": "c1"})
        c = CloudConversations(doc=doc, http=http)
        out = c.get("c1")
        self.assertEqual(out["id"], "c1")
        self.assertEqual(c.token, "new", "过期后未自动续期")


if __name__ == "__main__":
    unittest.main()
