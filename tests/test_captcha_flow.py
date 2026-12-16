# ruff: noqa: ANN201, ANN202, D100, D101, D102, INP001, PT009, SLF001

import unittest
from unittest.mock import AsyncMock, Mock

from custom_components.eufy_sdk import config_flow
from custom_components.eufy_sdk.api import (
    EufySdkApiClientCommunicationError,
    EufySdkApiClientError,
)


class CaptchaStepTests(unittest.IsolatedAsyncioTestCase):
    def _flow(self, after_submit: str):
        flow = config_flow.EufySdkFlowHandler()
        flow.hass = Mock()
        flow.context = {}
        client = Mock()
        client.submit_captcha = AsyncMock(return_value={"state": after_submit})
        client.auth_status = AsyncMock(
            return_value={"state": after_submit, "image": "data:image/png;base64,AA"}
        )
        flow._client = client
        flow.async_show_form = Mock(side_effect=lambda **kw: kw)
        return flow

    async def test_a_correct_captcha_that_leads_to_2fa_asks_for_the_code(self):
        # ha-eufy-sdk#49: eufy accepts the captcha, then emails a 2FA code.
        flow = self._flow("require_2fa")
        result = await flow.async_step_captcha({"answer": "AB12"})
        self.assertEqual(result["step_id"], "twofa")
        self.assertEqual(result["errors"], {})

    async def test_another_captcha_means_the_answer_was_wrong(self):
        flow = self._flow("require_captcha")
        result = await flow.async_step_captcha({"answer": "nope"})
        self.assertEqual(result["step_id"], "captcha")
        self.assertEqual(result["errors"], {"base": "invalid_captcha"})

    async def test_a_refusal_shows_eufys_reason_not_unknown_error(self):
        # ha-eufy-sdk-bridge#267: the bridge's ok:false reply escaped the step, and
        # Home Assistant showed "Unknown error occurred".
        flow = self._flow("pending")
        flow._client.submit_captcha = AsyncMock(
            side_effect=EufySdkApiClientError("login too frequent, retry later")
        )
        result = await flow.async_step_captcha({"answer": "AB12"})
        self.assertEqual(result["step_id"], "captcha")
        self.assertEqual(result["errors"], {"base": "login_refused"})
        self.assertEqual(
            result["description_placeholders"]["reason"],
            "login too frequent, retry later",
        )

    async def test_a_login_that_goes_back_to_pending_is_not_called_a_wrong_answer(self):
        flow = self._flow("pending")
        result = await flow.async_step_captcha({"answer": "AB12"})
        self.assertEqual(result["errors"], {"base": "login_refused"})

    async def test_a_lost_bridge_is_reported_as_cannot_connect(self):
        flow = self._flow("pending")
        flow._client.submit_captcha = AsyncMock(
            side_effect=EufySdkApiClientCommunicationError("not connected")
        )
        result = await flow.async_step_captcha({"answer": "AB12"})
        self.assertEqual(result["errors"], {"base": "cannot_connect"})


class TwoFactorStepTests(unittest.IsolatedAsyncioTestCase):
    def _flow(self):
        flow = config_flow.EufySdkFlowHandler()
        flow.hass = Mock()
        flow.context = {}
        flow._client = Mock()
        flow.async_show_form = Mock(side_effect=lambda **kw: kw)
        return flow

    async def test_a_wrong_code_is_still_invalid_2fa(self):
        flow = self._flow()
        flow._client.submit_2fa = AsyncMock(return_value={"state": "require_2fa"})
        result = await flow.async_step_twofa({"code": "123456"})
        self.assertEqual(result["errors"], {"base": "invalid_2fa"})

    async def test_a_refusal_shows_eufys_reason(self):
        flow = self._flow()
        flow._client.submit_2fa = AsyncMock(
            side_effect=EufySdkApiClientError("verification code expired")
        )
        result = await flow.async_step_twofa({"code": "123456"})
        self.assertEqual(result["errors"], {"base": "login_refused"})
        self.assertEqual(
            result["description_placeholders"]["reason"], "verification code expired"
        )


if __name__ == "__main__":
    unittest.main()
