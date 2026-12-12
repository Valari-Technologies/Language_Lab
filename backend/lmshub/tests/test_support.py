from unittest import mock

from django.core import mail
from django.test import override_settings

from lmshub.models import LmsDevice, LmsSupportMessage
from super_admin.models import LmsServer
from .base import BASE, HubTestBase


class SupportMessageTests(HubTestBase):
    def test_requires_paired_device_or_active_installation(self):
        res = self.post("support", {"subject": "Help", "message": "Audio broken"})
        self.assertEqual((res.status_code, res.json()["error"]), (401, "not_paired"))
        self.assertEqual(LmsSupportMessage.objects.count(), 0)

    def test_revoked_device_rejected(self):
        token = self.pair()
        LmsDevice.objects.update(revoked=True)
        res = self.post("support", {"subject": "Help", "message": "Audio broken"}, token=token)
        self.assertEqual((res.status_code, res.json()["error"]), (401, "revoked"))

    def test_paired_device_sends_email_to_configured_recipient(self):
        token = self.pair(pc_name="Lab PC 1")
        session_token = self.login(token, "AAR_1001").json()["sessionToken"]
        res = self.post(
            "support",
            {
                "ticketId": "SUP-123456",
                "category": "Technical Support",
                "subject": "Audio glitch",
                "message": "Microphone not recording on level 2",
                "rollNo": "AAR_1001",
                "recipient": "attacker@evil.example",
            },
            token=token,
            session=session_token,
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["emailSent"])
        self.assertEqual(data["ticketId"], "SUP-123456")

        self.assertEqual(len(mail.outbox), 1)
        sent = mail.outbox[0]
        self.assertEqual(sent.to, ["valaritechno@gmail.com"])
        self.assertIn("Audio glitch", sent.subject)
        self.assertIn("SUP-123456", sent.body)
        self.assertIn("Time (TIM_004)", sent.body)

        row = LmsSupportMessage.objects.get(ticket_id="SUP-123456")
        self.assertTrue(row.email_sent)
        self.assertEqual(row.school_id, self.school_a.school_id)
        self.assertEqual(row.student_id, self.s1.student_id)
        self.assertEqual(row.recipient, "valaritechno@gmail.com")

    def test_standalone_installation_id_accepted(self):
        LmsServer.objects.create(
            installationId="INST-STANDALONE1",
            serverName="Standalone PC",
            licenseKey="LMS-KEY-STAND1",
            school=self.school_a,
            license=self.license_a,
            status=LmsServer.Status.ACTIVE,
        )
        res = self.post(
            "support",
            {
                "installationId": "INST-STANDALONE1",
                "subject": "Bug report",
                "message": "Crash on exit",
                "category": "Bug Report",
            },
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["emailSent"])
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["valaritechno@gmail.com"])

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend")
    def test_console_backend_reports_not_sent_and_saves_record(self):
        token = self.pair()
        res = self.post("support", {"subject": "Help", "message": "Need help"}, token=token)
        self.assertEqual(res.status_code, 502)
        data = res.json()
        self.assertFalse(data["ok"])
        self.assertTrue(data["saved"])
        self.assertFalse(data["emailSent"])
        self.assertEqual(data["error"], "smtp_not_configured")
        self.assertEqual(LmsSupportMessage.objects.count(), 1)

    def test_smtp_exception_saves_error_and_returns_502(self):
        token = self.pair()
        with mock.patch("lmshub.views.send_mail", side_effect=RuntimeError("SMTP auth failed")):
            res = self.post("support", {"subject": "Help", "message": "Need help"}, token=token)
        self.assertEqual(res.status_code, 502)
        data = res.json()
        self.assertFalse(data["ok"])
        self.assertTrue(data["saved"])
        self.assertFalse(data["emailSent"])
        row = LmsSupportMessage.objects.get()
        self.assertFalse(row.email_sent)
        self.assertIn("SMTP auth failed", row.email_error)

    def test_validation_requires_subject_and_message(self):
        token = self.pair()
        r1 = self.post("support", {"subject": "", "message": "Body"}, token=token)
        self.assertEqual((r1.status_code, r1.json()["error"]), (400, "subject_required"))
        r2 = self.post("support", {"subject": "Hi", "message": "  "}, token=token)
        self.assertEqual((r2.status_code, r2.json()["error"]), (400, "message_required"))
