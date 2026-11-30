import time
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch
from xml.sax.saxutils import quoteattr

from gwen import hands, phone_eyes

PACKAGE = "com.discord"


def snapshot(*labels, field=None):
    buttons = "".join(
        f'<node text={quoteattr(label)} bounds="[0,0][80,40]" package="{PACKAGE}" clickable="true" />'
        for label in labels
    )
    body = f'<hierarchy>{buttons}{field or ""}</hierarchy>'.encode()
    root = phone_eyes.ui_tree(body)
    return phone_eyes.Snapshot("snapshot", time.monotonic(), "serial", PACKAGE, repr(body), root, phone_eyes.ui_elements(root))


class HandsTests(unittest.TestCase):
    def test_only_single_clickable_exact_match(self):
        state = snapshot("Search")
        _, args = hands.select_element(state, text="search")
        self.assertEqual(args, ("tap", "40", "20"))
        for other in (snapshot("Search", "Search"), snapshot("Search results")):
            with self.assertRaisesRegex(ValueError, "No unique clickable match") as exc:
                hands.select_element(other, text="Search")
            self.assertIn("<untrusted_data>", str(exc.exception))

    def test_stale_snapshot_identity_age_package_and_screen(self):
        state = snapshot("Search")
        for older in (
            None, replace(state, when=state.when - 31), replace(state, id="old"),
            replace(state, package="com.other"), replace(state, digest="old-screen"),
        ):
            with self.assertRaisesRegex(ValueError, "stale"):
                hands.select_element(state, index=1, snapshot_id=state.id, previous=older)

    def test_sensitive_match_and_app_blocklists(self):
        self.assertTrue(hands.sensitive("Place order", "Cart"))
        self.assertFalse(hands.sensitive("sender", "shopping"))
        for package in ("com.android.settings", "com.android.vending", "com.my.dialer", "com.bank.app"):
            with self.assertRaisesRegex(ValueError, "blocked|sensitive"):
                hands.permits_actions(package)

    def test_password_otp_pin_and_credit_card_fields(self):
        for attribute in ('password="true"', 'hint="Enter OTP"', 'resource-id="pin_input"',
                          'content-desc="card number"', 'text="123456"'):
            field = f'<node class="android.widget.EditText" focused="true" enabled="true" package="{PACKAGE}" {attribute} />'
            with self.assertRaisesRegex(ValueError, "password, OTP, PIN, or card"):
                hands.editable_field(snapshot(field=field).root, PACKAGE)

    def test_typing_validates_and_quotes_remote_argument(self):
        field = f'<node class="android.widget.EditText" focused="true" enabled="true" package="{PACKAGE}" />'
        with patch("gwen.hands.observe", return_value=(Mock(), snapshot(field=field))):
            for text in ("a" * 201, "bad; /bin/sh", "café", "new\nline", "1234 5678"):
                with self.assertRaises(ValueError):
                    hands.prepare("type_text", text=text)
            prepared, _ = hands.prepare("type_text", text="It's fine!")
        self.assertEqual(prepared["plan"].args, ("text", "'It'\"'\"'s%sfine!'"))
