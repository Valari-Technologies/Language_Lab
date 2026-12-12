from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from super_admin.models import Grade
from .models import Experience, PublishedPackage, PublishVersion

User = get_user_model()


class LessonLayoutTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user(username="author", password="x", role=User.Role.CONTENT_CREATOR)
        grade = Grade.objects.create(grade_name="Grade 5", sort_order=5)
        self.lesson = Experience.objects.create(title="Five", description="d", grade=grade, subject="English",
                                                language="English", difficulty="BEGINNER", estimated_duration=10,
                                                status="DRAFT", created_by=self.author)
        self.api = APIClient()
        self.api.force_authenticate(self.author)
        self.url = f"/api/v1/content/experiences/{self.lesson.id}/layout/"
        self.layout = {"1": {"quiz": {"question": {"x": 10, "width": 300, "opacity": 90}}}}

    def test_save_and_read_back_and_carried_into_runtime_json(self):
        self.assertEqual(self.api.put(self.url, {"layout": self.layout}, format="json").status_code, 200)
        self.assertEqual(self.api.get(self.url).json()["layout"], self.layout)
        data = self.api.get(f"/api/v1/content/experiences/{self.lesson.id}/preview/?runtime=1").json()
        self.assertEqual(data["layout"], self.layout)

    def test_layout_for_every_block_of_a_type_and_fill_the_box_are_kept(self):
        layout = {"1": {"blocktype:heading": {"card": {"width": 400, "x": 8}},
                        "screen:12": {"block-1/picture": {"width": 320, "height": 180, "cover": 1}}}}
        self.assertEqual(self.api.put(self.url, {"layout": layout}, format="json").status_code, 200)
        self.assertEqual(self.api.get(self.url).json()["layout"], layout)

    def test_layout_tells_the_published_version_and_does_not_touch_it(self):
        self.assertIsNone(self.api.get(self.url).json()["published_version"])  # never published
        package = PublishedPackage.objects.create(experience=self.lesson, package_name="Five", compression_status="COMPLETED")
        version = PublishVersion.objects.create(published_package=package, version_number="1.0", build_number=1,
                                                package_size=1, checksum="abc", published_by=self.author)
        saved = self.api.put(self.url, {"layout": self.layout}, format="json").json()
        self.assertEqual(saved["published_version"], "1.0")
        self.assertEqual(self.api.get(self.url).json()["published_version"], "1.0")
        version.refresh_from_db()
        self.assertEqual((version.version_number, version.build_number, version.checksum), ("1.0", 1, "abc"))

    def test_super_admin_can_load_and_change_the_layout(self):
        admin = User.objects.create_user(username="boss", password="x", role=User.Role.SUPER_ADMIN)
        self.api.force_authenticate(admin)
        self.assertEqual(self.api.put(self.url, {"layout": self.layout}, format="json").status_code, 200)
        self.assertEqual(self.api.get(self.url).json()["layout"], self.layout)
        data = self.api.get(f"/api/v1/content/experiences/{self.lesson.id}/preview/?runtime=1").json()
        self.assertEqual(data["layout"], self.layout)

    def test_teacher_cannot_change_the_layout(self):
        teacher = User.objects.create_user(username="teach", password="x", role=User.Role.TEACHER)
        self.api.force_authenticate(teacher)
        self.assertEqual(self.api.put(self.url, {"layout": self.layout}, format="json").status_code, 403)

    def test_runtime_json_has_no_layout_key_when_nothing_was_set(self):
        data = self.api.get(f"/api/v1/content/experiences/{self.lesson.id}/preview/?runtime=1").json()
        self.assertNotIn("layout", data)

    def test_bad_values_are_refused(self):
        bad = {"1": {"quiz": {"question": {"colour": 5}}}}
        self.assertEqual(self.api.put(self.url, {"layout": bad}, format="json").status_code, 400)
        bad = {"1": {"quiz": {"question": {"x": "10"}}}}
        self.assertEqual(self.api.put(self.url, {"layout": bad}, format="json").status_code, 400)

    def test_can_change_while_waiting_for_approval_and_the_package_gets_it(self):
        self.lesson.status = Experience.Status.PENDING_APPROVAL
        self.lesson.save()
        self.assertEqual(self.api.put(self.url, {"layout": self.layout}, format="json").status_code, 200)
        data = self.api.get(f"/api/v1/content/experiences/{self.lesson.id}/preview/?runtime=1").json()
        self.assertEqual(data["layout"], self.layout)