import logging
from rest_framework import viewsets, status, filters
from rest_framework.views import APIView
from rest_framework.response import Response

logger = logging.getLogger(__name__)
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import MultiPartParser, FormParser

from accounts.permissions import IsContentCreatorOrSuperAdmin, IsSuperAdmin, IsContentCreator
from .levels import level_taken_by, parse_level
from .models import (
    Experience,
    LearningOutcome,
    ActivitySkill,
    Activity,
    Screen,
    Media,
    ValidationReport,
    PublishedPackage,
    PublishVersion,
    Notification,
)
from .serializers import (
    ExperienceSerializer,
    ExperienceDetailSerializer,
    ActivitySerializer,
    ActivityDetailSerializer,
    ActivitySkillSerializer,
    ScreenSerializer,
    MediaSerializer,
    MediaUploadSerializer,
    MediaUsageSerializer,
    NotificationSerializer,
    LearningOutcomeSerializer,
    ValidationReportSerializer,
    PublishVersionSerializer,
    PublishedPackageSerializer,
    PublishResponseSerializer,
)


class StandardResultsSetPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 1000


class ExperienceViewSet(viewsets.ModelViewSet):
    pagination_class = StandardResultsSetPagination

    def get_permissions(self):
        if self.action in ("list", "retrieve", "activities"):
            from accounts.permissions import IsContentCreatorOrSuperAdminOrSchoolUser
            return [IsAuthenticated(), IsContentCreatorOrSuperAdminOrSchoolUser()]
        if self.action == "preview" and getattr(self.request.user, "role", None) in ("TEACHER", "SCHOOL_ADMIN"):
            # a teacher or school admin views the lessons of their own school; get_queryset limits which ones
            return [IsAuthenticated()]
        if self.action in ("destroy", "preview"):
            return [IsAuthenticated(), IsContentCreatorOrSuperAdmin()]
        return [IsAuthenticated(), IsContentCreator()]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ["title", "description", "subject"]
    ordering_fields = ["updated_at", "created_at", "title"]
    ordering = ["-updated_at"]

    def get_queryset(self):
        queryset = Experience.objects.filter(is_deleted=False).select_related("grade", "created_by")

        # Filter for school tenants (only show published experiences within tenant scope)
        role = getattr(self.request.user, "role", None)
        if role in ["SCHOOL_ADMIN", "TEACHER", "STUDENT"]:
            from django.db.models import Q as _Q
            visible = _Q(status__in=["APPROVED", "PUBLISHED"])
            if self.action == "preview":
                # a lesson already published stays viewable while a newer version waits for approval
                visible |= _Q(published_package__isnull=False)
            queryset = queryset.filter(visible)
            from accounts.scoping import get_user_school
            school = get_user_school(self.request.user)
            if school is None:
                return queryset.none()

            from django.db.models import Q
            from assessments.models import ExperienceAssignment

            if role == "SCHOOL_ADMIN":
                from school_admin.models import Class
                school_classes = Class.objects.filter(school=school, is_active=True)
                school_grade_ids = list(school_classes.exclude(grade__isnull=True).values_list("grade_id", flat=True).distinct())

                assignments = ExperienceAssignment.objects.filter(school=school)
                assigned_grade_ids = list(assignments.exclude(grade__isnull=True).values_list("grade_id", flat=True).distinct())
                assigned_refs = list(assignments.values_list("experience_ref", flat=True).distinct())

                assigned_exp_ids = []
                for ref in assigned_refs:
                    if ref and str(ref).isdigit():
                        assigned_exp_ids.append(int(ref))
                    elif ref and str(ref).startswith("EXP-") and str(ref)[4:].isdigit():
                        assigned_exp_ids.append(int(str(ref)[4:]))

                all_grades = set(school_grade_ids + assigned_grade_ids)
                if not all_grades and not assigned_exp_ids and not assigned_refs:
                    return queryset.none()

                filter_q = Q()
                if all_grades:
                    filter_q |= Q(grade_id__in=all_grades)
                if assigned_exp_ids:
                    filter_q |= Q(id__in=assigned_exp_ids)
                if assigned_refs:
                    filter_q |= Q(title__in=assigned_refs)
                queryset = queryset.filter(filter_q)

            elif role == "TEACHER":
                from school_admin.models import TeacherClass
                teacher_classes = TeacherClass.objects.filter(teacher__user=self.request.user, class_obj__is_active=True)
                teacher_grade_ids = list(teacher_classes.exclude(class_obj__grade__isnull=True).values_list("class_obj__grade_id", flat=True).distinct())

                assignments = ExperienceAssignment.objects.filter(
                    school=school
                ).filter(
                    Q(class_obj__in=teacher_classes.values_list("class_obj", flat=True)) |
                    Q(assigned_by=self.request.user)
                )
                assigned_grade_ids = list(assignments.exclude(grade__isnull=True).values_list("grade_id", flat=True).distinct())
                assigned_refs = list(assignments.values_list("experience_ref", flat=True).distinct())

                assigned_exp_ids = []
                for ref in assigned_refs:
                    if ref and str(ref).isdigit():
                        assigned_exp_ids.append(int(ref))
                    elif ref and str(ref).startswith("EXP-") and str(ref)[4:].isdigit():
                        assigned_exp_ids.append(int(str(ref)[4:]))

                all_grades = set(teacher_grade_ids + assigned_grade_ids)
                if not all_grades and not assigned_exp_ids and not assigned_refs:
                    return queryset.none()

                filter_q = Q()
                if all_grades:
                    filter_q |= Q(grade_id__in=all_grades)
                if assigned_exp_ids:
                    filter_q |= Q(id__in=assigned_exp_ids)
                if assigned_refs:
                    filter_q |= Q(title__in=assigned_refs)
                queryset = queryset.filter(filter_q)

            elif role == "STUDENT":
                from teacher.models import Student
                from super_admin.models import Grade
                import re

                student = Student.objects.filter(user=self.request.user, school=school).first()
                student_grade_id = None
                if student and student.grade:
                    m = re.search(r'\d+', str(student.grade))
                    if m:
                        grade_num = int(m.group(0))
                        g = Grade.objects.filter(grade_name__icontains=str(grade_num)).first()
                        if g:
                            student_grade_id = g.id

                assignments = ExperienceAssignment.objects.filter(school=school)
                if student_grade_id:
                    assignments = assignments.filter(Q(grade_id=student_grade_id) | Q(grade__isnull=True))
                assigned_refs = list(assignments.values_list("experience_ref", flat=True).distinct())

                assigned_exp_ids = []
                for ref in assigned_refs:
                    if ref and str(ref).isdigit():
                        assigned_exp_ids.append(int(ref))
                    elif ref and str(ref).startswith("EXP-") and str(ref)[4:].isdigit():
                        assigned_exp_ids.append(int(str(ref)[4:]))

                if not student_grade_id and not assigned_exp_ids and not assigned_refs:
                    return queryset.none()

                filter_q = Q()
                if student_grade_id:
                    filter_q |= Q(grade_id=student_grade_id)
                if assigned_exp_ids:
                    filter_q |= Q(id__in=assigned_exp_ids)
                if assigned_refs:
                    filter_q |= Q(title__in=assigned_refs)
                queryset = queryset.filter(filter_q)
        

        grade = self.request.query_params.get("grade")
        status_param = self.request.query_params.get("status")
        difficulty = self.request.query_params.get("difficulty")
        subject = self.request.query_params.get("subject")
        tags = self.request.query_params.get("tags")

        if grade:
            queryset = queryset.filter(grade_id=grade)
        if status_param:
            queryset = queryset.filter(status=status_param)
        if difficulty:
            queryset = queryset.filter(difficulty=difficulty)
        if subject:
            queryset = queryset.filter(subject__iexact=subject)
        if tags:
            tag_list = [t.strip() for t in tags.split(",") if t.strip()]
            for tag in tag_list:
                queryset = queryset.filter(tags__contains=tag)

        return queryset

    def get_serializer_class(self):
        if self.action in ["retrieve", "duplicate", "archive", "publish"]:
            return ExperienceDetailSerializer
        return ExperienceSerializer

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        instance.is_deleted = True
        instance.save()
        # Delete associated PublishedPackage to cascade delete obsolete version entries
        PublishedPackage.objects.filter(experience=instance).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"])
    def duplicate(self, request, pk=None):
        experience = self.get_object()
        
        # Deep copy experience metadata
        new_experience = Experience.objects.get(pk=experience.pk)
        new_experience.pk = None
        new_experience.title = f"{experience.title} (Copy)"
        new_experience.status = Experience.Status.DRAFT
        new_experience.created_by = request.user
        new_experience.is_deleted = False
        new_experience.save()
        
        # Copy learning outcomes
        for outcome in experience.learning_outcomes.all():
            outcome.pk = None
            outcome.experience = new_experience
            outcome.save()

        # Copy activities and nested screens
        for activity in experience.activities.all():
            old_activity_pk = activity.pk
            skills = list(activity.skills.all())
            
            activity.pk = None
            activity.experience = new_experience
            activity.save()
            activity.skills.set(skills)
            
            old_activity = Activity.objects.get(pk=old_activity_pk)
            for screen in old_activity.screens.all():
                screen.pk = None
                screen.activity = activity
                screen.save()

        serializer = ExperienceDetailSerializer(new_experience)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def archive(self, request, pk=None):
        experience = self.get_object()
        experience.status = Experience.Status.REJECTED
        experience.save()
        serializer = ExperienceDetailSerializer(experience)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"])
    def publish(self, request, pk=None):
        experience = self.get_object()
        experience.status = Experience.Status.PENDING_APPROVAL
        experience.save()
        serializer = ExperienceDetailSerializer(experience)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["get"], url_path="activities")
    def activities(self, request, pk=None):
        experience = self.get_object()
        activities = experience.activities.all().order_by("display_order")
        serializer = ActivitySerializer(activities, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def _published_version(self, experience):
        """Version name of the newest published package of this lesson, or None when it was never published."""
        latest = PublishVersion.objects.filter(published_package__experience=experience).order_by("-published_at").first()
        return latest.version_number if latest else None

    @action(detail=True, methods=["get", "put"])
    def layout(self, request, pk=None):
        """The LMS layout (element positions and sizes) of this lesson. Saved with the lesson, so the Super Admin's
        approval of the lesson approves it and the published package carries it. A package that is already published
        does not change: the lesson has to be submitted again under a new version (published_version tells the CMS)."""
        experience = self.get_object()
        if request.method == "GET":
            return Response({"layout": experience.layout or {}, "published_version": self._published_version(experience)},
                            status=status.HTTP_200_OK)
        if experience.status == Experience.Status.PENDING_APPROVAL:
            return Response({"detail": "This lesson is waiting for approval; its layout cannot change now."},
                            status=status.HTTP_400_BAD_REQUEST)
        data = request.data.get("layout")
        if not isinstance(data, dict):
            return Response({"detail": "layout must be an object."}, status=status.HTTP_400_BAD_REQUEST)
        # {zone: {cardType: {elementId: {prop: number}}}}
        allowed = {"width", "height", "x", "y", "fontSize", "brightness", "opacity", "cover"}
        clean = {}
        for zone, cards in data.items():
            if not isinstance(cards, dict):
                return Response({"detail": "Invalid layout."}, status=status.HTTP_400_BAD_REQUEST)
            for card_type, elements in cards.items():
                if not isinstance(elements, dict):
                    return Response({"detail": "Invalid layout."}, status=status.HTTP_400_BAD_REQUEST)
                for element_id, props in elements.items():
                    if not isinstance(props, dict):
                        return Response({"detail": "Invalid layout."}, status=status.HTTP_400_BAD_REQUEST)
                    for key, value in props.items():
                        if key not in allowed or isinstance(value, bool) or not isinstance(value, (int, float)):
                            return Response({"detail": f"Invalid layout value: {key}."}, status=status.HTTP_400_BAD_REQUEST)
                    clean.setdefault(str(zone), {}).setdefault(str(card_type), {})[str(element_id)] = props
        experience.layout = clean
        experience.save(update_fields=["layout", "updated_at"])
        return Response({"layout": experience.layout, "published_version": self._published_version(experience)},
                        status=status.HTTP_200_OK)

    @action(detail=True, methods=["get"])
    def preview(self, request, pk=None):
        experience = self.get_object()
        from content_studio.services.preview_service import get_experience_preview_payload
        payload = get_experience_preview_payload(experience, request)
        # not "?format=": Django REST Framework reserves that name for the response format and answers 404 to unknown ones
        if request.query_params.get("runtime") == "1":
            # The same JSON the package carries as experience.json, with absolute media URLs, for the LMS Engine preview.
            from content_studio.services.runtime_contact import build_runtime_experience
            from content_studio.services.runtime_payload import absolutize_media_urls
            runtime = build_runtime_experience(experience, payload)
            # every "/media/..." path (including images inside Drag and Drop pairs, Flashcards and so on) becomes a full URL
            return Response(absolutize_media_urls(runtime, request), status=status.HTTP_200_OK)
        return Response(payload, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="learning-outcomes")
    def add_learning_outcome(self, request, pk=None):
        experience = self.get_object()
        text = request.data.get("text")
        if not text:
            return Response({"text": ["This field is required."]}, status=status.HTTP_400_BAD_REQUEST)
        outcome = LearningOutcome.objects.create(experience=experience, text=text)
        serializer = LearningOutcomeSerializer(outcome)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post", "delete"], url_path="tags")
    def tags(self, request, pk=None):
        experience = self.get_object()
        tags_payload = request.data.get("tags")
        if not tags_payload:
            return Response({"tags": ["This field is required."]}, status=status.HTTP_400_BAD_REQUEST)
        if isinstance(tags_payload, str):
            tags_payload = [tags_payload]
            
        current_tags = list(experience.tags) if experience.tags else []
        
        if request.method == "POST":
            for tag in tags_payload:
                if tag not in current_tags:
                    current_tags.append(tag)
            experience.tags = current_tags
            experience.save()
            return Response(ExperienceDetailSerializer(experience).data, status=status.HTTP_200_OK)
            
        elif request.method == "DELETE":
            new_tags = [t for t in current_tags if t not in tags_payload]
            experience.tags = new_tags
            experience.save()
            return Response(ExperienceDetailSerializer(experience).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"])
    def validate(self, request, pk=None):
        experience = self.get_object()
        # Stub validation report for Phase 3 (Real logic is in Phase 5)
        return Response({
            "experience_id": experience.id,
            "status": "success",
            "message": "Stub validation successful. Real validation engine is Phase 5.",
            "errors": [],
            "warnings": []
        }, status=status.HTTP_200_OK)


class ActivitySkillViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated]
    queryset = ActivitySkill.objects.all().order_by("name")
    serializer_class = ActivitySkillSerializer
    pagination_class = None


class ActivityViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, IsContentCreatorOrSuperAdmin]
    queryset = Activity.objects.all().prefetch_related("skills", "screens")

    def get_serializer_class(self):
        if self.action in ["retrieve", "create", "update", "partial_update"]:
            return ActivityDetailSerializer
        return ActivitySerializer

    def perform_create(self, serializer):
        from django.db.models import Max
        experience = serializer.validated_data["experience"]
        max_order = experience.activities.aggregate(Max('display_order'))['display_order__max'] or 0
        serializer.save(display_order=max_order + 1)

    @action(detail=True, methods=["get"])
    def screens(self, request, pk=None):
        activity = self.get_object()
        screens = activity.screens.all().order_by("display_order")
        serializer = ScreenSerializer(screens, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["get"])
    def preview(self, request, pk=None):
        activity = self.get_object()
        from content_studio.services.preview_service import get_experience_preview_payload
        payload = get_experience_preview_payload(activity.experience, request)
        act_data = next((a for a in payload["activities"] if a["id"] == activity.id), None)
        if not act_data:
            return Response({"error": "Activity not found in preview payload."}, status=status.HTTP_404_NOT_FOUND)
        return Response(act_data, status=status.HTTP_200_OK)

    @action(detail=False, methods=["patch"], url_path="reorder")
    def reorder(self, request):
        ids = request.data.get("ids")
        if not ids or not isinstance(ids, list):
            return Response({"ids": ["List of IDs is required."]}, status=status.HTTP_400_BAD_REQUEST)
            
        activities = Activity.objects.filter(id__in=ids).select_related("experience")
        if len(activities) != len(ids):
            return Response({"error": "Some Activity IDs do not exist."}, status=status.HTTP_400_BAD_REQUEST)
            
        experience_ids = {act.experience_id for act in activities}
        if len(experience_ids) > 1:
            return Response({"error": "Activities must belong to the same Experience."}, status=status.HTTP_400_BAD_REQUEST)
            
        parent_id = experience_ids.pop()
        
        from django.db import transaction
        try:
            with transaction.atomic():
                for i, act_id in enumerate(ids):
                    Activity.objects.filter(id=act_id).update(display_order=-(i+1))
                for i, act_id in enumerate(ids):
                    Activity.objects.filter(id=act_id).update(display_order=(i+1))
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
            
        ordered_activities = Activity.objects.filter(experience_id=parent_id).order_by("display_order")
        serializer = ActivitySerializer(ordered_activities, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)


class ScreenViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, IsContentCreatorOrSuperAdmin]
    queryset = Screen.objects.all().select_related("activity")
    serializer_class = ScreenSerializer

    def perform_create(self, serializer):
        from django.db.models import Max
        activity = serializer.validated_data["activity"]
        max_order = activity.screens.aggregate(Max('display_order'))['display_order__max'] or 0
        serializer.save(display_order=max_order + 1)

    @action(detail=False, methods=["patch"], url_path="reorder")
    def reorder(self, request):
        ids = request.data.get("ids")
        if not ids or not isinstance(ids, list):
            return Response({"ids": ["List of IDs is required."]}, status=status.HTTP_400_BAD_REQUEST)
            
        screens = Screen.objects.filter(id__in=ids).select_related("activity")
        if len(screens) != len(ids):
            return Response({"error": "Some Screen IDs do not exist."}, status=status.HTTP_400_BAD_REQUEST)
            
        activity_ids = {scr.activity_id for scr in screens}
        if len(activity_ids) > 1:
            return Response({"error": "Screens must belong to the same Activity."}, status=status.HTTP_400_BAD_REQUEST)
            
        parent_id = activity_ids.pop()
        
        from django.db import transaction
        try:
            with transaction.atomic():
                for i, scr_id in enumerate(ids):
                    Screen.objects.filter(id=scr_id).update(display_order=-(i+1))
                for i, scr_id in enumerate(ids):
                    Screen.objects.filter(id=scr_id).update(display_order=(i+1))
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
            
        ordered_screens = Screen.objects.filter(activity_id=parent_id).order_by("display_order")
        serializer = ScreenSerializer(ordered_screens, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"])
    def duplicate(self, request, pk=None):
        from django.db.models import Max
        screen = self.get_object()
        
        max_order = screen.activity.screens.aggregate(Max('display_order'))['display_order__max'] or 0
        new_order = max_order + 1
        
        new_screen = Screen.objects.get(pk=screen.pk)
        new_screen.pk = None
        new_screen.title = f"{screen.title} (Copy)"
        new_screen.display_order = new_order
        new_screen.save()
        
        serializer = ScreenSerializer(new_screen)
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class LearningOutcomeViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, IsContentCreatorOrSuperAdmin]
    queryset = LearningOutcome.objects.all()
    serializer_class = LearningOutcomeSerializer
    # Allow full CRUD: list/retrieve (GET), create (POST), update (PATCH), destroy (DELETE)
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]


class MediaViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, IsContentCreatorOrSuperAdmin]
    pagination_class = StandardResultsSetPagination
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ["name", "folder", "tags"]
    ordering_fields = ["upload_date", "name"]
    ordering = ["-upload_date"]

    def get_queryset(self):
        queryset = Media.objects.all().select_related("uploaded_by")
        media_type = self.request.query_params.get("media_type")
        folder = self.request.query_params.get("folder")
        tags = self.request.query_params.get("tags")

        if media_type:
            queryset = queryset.filter(media_type=media_type)
        if folder:
            queryset = queryset.filter(folder=folder)
        if tags:
            queryset = queryset.filter(tags__contains=tags)

        return queryset

    def get_serializer_class(self):
        if self.action in ("upload", "replace"):
            return MediaUploadSerializer
        return MediaSerializer

    def create(self, request, *args, **kwargs):
        return Response(
            {"error": "Method POST not allowed on list view. Please use /api/v1/content/media/upload/ for file uploads."},
            status=status.HTTP_405_METHOD_NOT_ALLOWED
        )

    @action(detail=False, methods=["post"], url_path="upload", parser_classes=[MultiPartParser, FormParser])
    def upload(self, request):
        serializer = MediaUploadSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        
        uploaded_file = serializer.validated_data["file"]
        name = serializer.validated_data.get("name")
        folder = serializer.validated_data.get("folder", "")
        tags = serializer.validated_data.get("tags", [])
        
        from django.core.exceptions import ValidationError
        from .security import validate_file_security, sanitize_and_generate_stored_filename
        
        try:
            media_type = validate_file_security(uploaded_file)
        except ValidationError as e:
            return Response({"error": list(e.messages)[0]}, status=status.HTTP_400_BAD_REQUEST)
            
        original_filename = uploaded_file.name
        stored_filename = sanitize_and_generate_stored_filename(original_filename)
        
        if not name:
            name = original_filename
            
        from django.core.files.storage import default_storage
        from django.utils import timezone
        
        try:
            saved_path = default_storage.save(f"media_library/{stored_filename}", uploaded_file)
        except Exception as e:
            return Response({"error": f"Failed to save file: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
            
        media_asset = Media.objects.create(
            name=name,
            file=saved_path,
            media_type=media_type,
            file_size=uploaded_file.size,
            folder=folder,
            tags=tags,
            original_filename=original_filename,
            stored_filename=stored_filename,
            uploaded_by=request.user,
            uploaded_at=timezone.now()
        )
        
        media_asset.url = request.build_absolute_uri(media_asset.file.url) if media_asset.file else ""
        media_asset.save()
        
        return Response(MediaSerializer(media_asset).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="replace", parser_classes=[MultiPartParser, FormParser])
    def replace(self, request, pk=None):
        media = self.get_object()
        file_obj = request.FILES.get("file")
        if not file_obj:
            return Response({"file": ["This field is required."]}, status=status.HTTP_400_BAD_REQUEST)
            
        from django.core.exceptions import ValidationError
        from .security import validate_file_security, sanitize_and_generate_stored_filename
        
        try:
            media_type = validate_file_security(file_obj)
        except ValidationError as e:
            return Response({"error": list(e.messages)[0]}, status=status.HTTP_400_BAD_REQUEST)
            
        old_file_path = media.file.name if media.file else None
        
        from django.core.files.storage import default_storage
        from django.utils import timezone
        
        original_filename = file_obj.name
        stored_filename = sanitize_and_generate_stored_filename(original_filename)
        
        try:
            saved_path = default_storage.save(f"media_library/{stored_filename}", file_obj)
        except Exception as e:
            return Response({"error": f"Failed to save replacement file: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
            
        media.file = saved_path
        media.media_type = media_type
        media.file_size = file_obj.size
        media.original_filename = original_filename
        media.stored_filename = stored_filename
        media.uploaded_at = timezone.now()
        media.uploaded_by = request.user
        media.url = request.build_absolute_uri(media.file.url) if media.file else ""
        media.save()
        
        if old_file_path and default_storage.exists(old_file_path):
            try:
                default_storage.delete(old_file_path)
            except:
                pass
                
        return Response(MediaSerializer(media).data, status=status.HTTP_200_OK)

    def destroy(self, request, *args, **kwargs):
        media = self.get_object()
        force_delete = request.query_params.get("force", "").lower() == "true"
        
        all_screens = Screen.objects.filter(activity__experience__is_deleted=False).select_related("activity__experience")
        usages = []
        for scr in all_screens:
            is_used = False
            content_str = str(scr.content).lower()
            if str(media.id) in content_str:
                is_used = True
            elif media.name.lower() in content_str:
                is_used = True
            elif media.url and media.url.lower() in content_str:
                is_used = True
            elif media.file and media.file.name.lower() in content_str:
                is_used = True
                
            if is_used:
                usages.append({
                    "experience_id": scr.activity.experience.id,
                    "experience_title": scr.activity.experience.title,
                    "activity_id": scr.activity.id,
                    "activity_title": scr.activity.title,
                    "screen_id": scr.id,
                    "screen_title": scr.title
                })
                
        if usages and not force_delete:
            return Response(
                {
                    "error": f"Media is currently in use by {len(usages)} screens.",
                    "usages": usages
                },
                status=status.HTTP_409_CONFLICT
            )
            
        file_path = media.file.name if media.file else None
        
        response = super().destroy(request, *args, **kwargs)
        
        if file_path:
            from django.core.files.storage import default_storage
            try:
                if default_storage.exists(file_path):
                    default_storage.delete(file_path)
            except:
                pass
                
        return response

    @action(detail=True, methods=["get"])
    def usage(self, request, pk=None):
        media = self.get_object()
        all_screens = Screen.objects.filter(activity__experience__is_deleted=False).select_related("activity__experience")
        usages = []
        for scr in all_screens:
            is_used = False
            content_str = str(scr.content).lower()
            if str(media.id) in content_str:
                is_used = True
            elif media.name.lower() in content_str:
                is_used = True
            elif media.url and media.url.lower() in content_str:
                is_used = True
            elif media.file and media.file.name.lower() in content_str:
                is_used = True

            if is_used:
                usages.append({
                    "experience_id": scr.activity.experience.id,
                    "experience_title": scr.activity.experience.title,
                    "activity_id": scr.activity.id,
                    "activity_title": scr.activity.title,
                    "screen_id": scr.id,
                    "screen_title": scr.title
                })

        serializer = MediaUsageSerializer(usages, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)


class DashboardSummaryAPIView(APIView):
    permission_classes = [IsAuthenticated, IsContentCreatorOrSuperAdmin]

    def get(self, request):
        total_experiences = Experience.objects.filter(is_deleted=False).count()
        draft_experiences = Experience.objects.filter(is_deleted=False, status=Experience.Status.DRAFT).count()
        published_experiences = Experience.objects.filter(is_deleted=False, status=Experience.Status.APPROVED).count()
        total_media_assets = Media.objects.count()

        return Response({
            "total_experiences": total_experiences,
            "draft_experiences": draft_experiences,
            "published_experiences": published_experiences,
            "total_media_assets": total_media_assets
        }, status=status.HTTP_200_OK)


class DashboardRecentExperiencesAPIView(APIView):
    permission_classes = [IsAuthenticated, IsContentCreatorOrSuperAdmin]

    def get(self, request):
        experiences = Experience.objects.filter(is_deleted=False).select_related("grade").order_by("-updated_at")[:5]
        serializer = ExperienceSerializer(experiences, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)


class DashboardRecentActivityAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        role = getattr(user, "role", "STUDENT")
        activities = []

        if role == "SUPER_ADMIN":
            from super_admin.models import School, Grade, ActivityLog
            from accounts.models import User

            recent_schools = School.objects.all().order_by("-updated_at")[:15]
            for sch in recent_schools:
                act_type = "school_created" if sch.created_at == sch.updated_at else "school_updated"
                action_text = "was created" if act_type == "school_created" else "was updated"
                activities.append({
                    "id": f"school-{sch.school_id}",
                    "activity_type": act_type,
                    "message": f"School '{sch.school_name}' {action_text}.",
                    "timestamp": sch.updated_at
                })

            recent_admins = User.objects.filter(role="SCHOOL_ADMIN").order_by("-date_joined")[:10]
            for adm in recent_admins:
                name = adm.full_name or adm.username
                activities.append({
                    "id": f"school-admin-{adm.id}",
                    "activity_type": "school_admin_added",
                    "message": f"School Admin '{name}' was created.",
                    "timestamp": adm.date_joined
                })

            recent_grades = Grade.objects.all().order_by("-updated_at")[:10]
            for g in recent_grades:
                act_type = "grade_created" if g.created_at == g.updated_at else "grade_updated"
                action_text = "was created" if act_type == "grade_created" else "was updated"
                activities.append({
                    "id": f"grade-{g.id}",
                    "activity_type": act_type,
                    "message": f"Grade '{g.grade_name}' {action_text}.",
                    "timestamp": g.updated_at
                })

            logs = ActivityLog.objects.all().order_by("-created_at")[:50]
            for log in logs:
                activities.append({
                    "id": f"activity-log-{log.id}",
                    "activity_type": log.activity_type,
                    "message": log.message,
                    "timestamp": log.created_at
                })

        elif role == "CONTENT_CREATOR":
            recent_experiences = Experience.objects.filter(is_deleted=False).order_by("-updated_at")[:15]
            for s in recent_experiences:
                activities.append({
                    "id": f"experience-{s.id}",
                    "activity_type": "experience_edited",
                    "message": f"Experience '{s.title}' was updated.",
                    "timestamp": s.updated_at
                })

            recent_media = Media.objects.all().order_by("-upload_date")[:15]
            for m in recent_media:
                activities.append({
                    "id": f"media-{m.id}",
                    "activity_type": "media_uploaded",
                    "message": f"Media asset '{m.name}' was uploaded.",
                    "timestamp": m.upload_date
                })

        elif role == "SCHOOL_ADMIN":
            from school_admin.models import Teacher, Class
            from teacher.models import Student
            
            school = None
            if hasattr(user, "school_admin_profile"):
                school = user.school_admin_profile.school
            
            if school:
                recent_teachers = Teacher.objects.filter(school=school).order_by("-created_at")[:10]
                for t in recent_teachers:
                    activities.append({
                        "id": f"teacher-{t.teacher_id}",
                        "activity_type": "teacher_registered",
                        "message": f"Teacher '{t.user.full_name or t.user.username}' was registered.",
                        "timestamp": t.created_at
                    })
                
                recent_classes = Class.objects.filter(school=school).order_by("-created_at")[:10]
                for c in recent_classes:
                    activities.append({
                        "id": f"class-{c.class_id}",
                        "activity_type": "class_created",
                        "message": f"Class '{c.class_name}' was created.",
                        "timestamp": c.created_at
                    })

                recent_students = Student.objects.filter(school=school).order_by("-created_at")[:10]
                for st in recent_students:
                    activities.append({
                        "id": f"student-{st.student_id}",
                        "activity_type": "student_registered",
                        "message": f"Student '{st.user.full_name or st.user.username}' enrolled.",
                        "timestamp": st.created_at
                    })
            
        elif role == "TEACHER":
            from school_admin.models import Teacher, Class
            from teacher.models import Student
            from django.db.models import Q
            import re
            
            teacher = Teacher.objects.filter(user=user).first()
            if teacher:
                teacher_classes = Class.objects.filter(teacherclass__teacher=teacher).select_related("grade")
                if teacher_classes.exists():
                    def extract_class_section(class_name):
                        if not class_name:
                            return ""
                        name = class_name.strip().upper()
                        if '-' in name:
                            part = name.split('-')[-1].strip()
                            if part and part.isalpha() and len(part) == 1:
                                return part
                        if name and name[-1].isalpha():
                            return name[-1]
                        return ""

                    def normalize_grade(grade_str):
                        if not grade_str:
                            return ""
                        match = re.search(r"\d+", str(grade_str))
                        if match:
                            return match.group(0)
                        return str(grade_str).strip().upper()

                    q_filter = Q()
                    for cls in teacher_classes:
                        grade_norm = normalize_grade(cls.grade.grade_name if cls.grade else "")
                        section_norm = extract_class_section(cls.class_name).strip().upper()
                        ay_norm = (cls.academic_year or "").replace(" ", "").upper()

                        class_q = Q()
                        if grade_norm:
                            class_q &= (
                                Q(grade__icontains=grade_norm) |
                                Q(grade__icontains=f"Grade {grade_norm}") |
                                Q(grade__icontains=f"Class {grade_norm}")
                            )
                        if section_norm:
                            class_q &= (
                                Q(section__iexact=section_norm) |
                                Q(section__icontains=f"Section {section_norm}")
                            )
                        if ay_norm:
                            ay_with_spaces = f"{ay_norm[:4]} - {ay_norm[5:]}" if len(ay_norm) == 9 and ay_norm[4] == '-' else ay_norm
                            class_q &= (
                                Q(academic_year__iexact=ay_norm) |
                                Q(academic_year__iexact=ay_with_spaces) |
                                Q(academic_year__isnull=True) |
                                Q(academic_year="")
                            )
                        q_filter |= class_q

                    recent_students = Student.objects.filter(school=teacher.school).filter(q_filter).select_related("user").order_by("-created_at")[:15]
                    for st in recent_students:
                        activities.append({
                            "id": f"student-{st.student_id}",
                            "activity_type": "student_enrolled",
                            "message": f"Student '{st.user.full_name or st.user.username}' was enrolled.",
                            "timestamp": st.created_at
                        })

        activities.sort(key=lambda x: x["timestamp"], reverse=True)
        recent_activities = activities[:50]

        for act in recent_activities:
            if hasattr(act["timestamp"], "isoformat"):
                act["timestamp"] = act["timestamp"].isoformat()
            else:
                act["timestamp"] = str(act["timestamp"])

        return Response(recent_activities, status=status.HTTP_200_OK)


def _check_and_generate_lms_expiry_notifications(user):
    try:
        from django.utils import timezone
        from super_admin.models import School, LmsServer, License, SchoolAdminProfile
        from accounts.scoping import get_user_school
        from super_admin.licensing import license_today
        today = license_today()  # the same cutoff as the status answers: the end of the expiry day in the schools' time zone

        def _notify_admins_for_key(school, key_display, diff_days, exp_date):
            admin_users = set()
            if school.schoolAdminId:
                admin_users.add(school.schoolAdminId)
            for prof in SchoolAdminProfile.objects.filter(school=school).select_related("user"):
                admin_users.add(prof.user)

            if diff_days == 1:
                title = "LMS License Expiring Soon"
                msg = f"Your LMS license key ({key_display}) is due to expire tomorrow ({exp_date}). Please renew it to avoid service interruption."
                notif_type = Notification.NotificationType.WARNING
            elif diff_days == 0:
                # a key works through the end of its expiry day: on that day it expires today, it is not expired yet
                title = "LMS License Expires Today"
                msg = f"Your LMS license key ({key_display}) expires today ({exp_date}). It will stop working at the end of today. Please renew it to avoid service interruption."
                notif_type = Notification.NotificationType.WARNING
            elif diff_days < 0:
                title = "LMS License Expired"
                msg = f"Your LMS license key ({key_display}) expired on {exp_date}. Access has been suspended. Please contact your administrator to renew."
                notif_type = Notification.NotificationType.ERROR
            else:
                return

            for u in admin_users:
                if not Notification.objects.filter(user=u, title=title, message=msg, created_at__date=today).exists():
                    Notification.objects.create(
                        user=u,
                        title=title,
                        message=msg,
                        notification_type=notif_type,
                    )

        if user.role == "SCHOOL_ADMIN":
            school = get_user_school(user)
            if school:
                servers = LmsServer.objects.filter(school=school, status=LmsServer.Status.ACTIVE)
                for srv in servers:
                    exp = srv.expiryDate or (srv.license and srv.license.expiryDate)
                    if exp:
                        diff = (exp - today).days
                        _notify_admins_for_key(school, srv.licenseKey or srv.serverName, diff, exp)

                lic = getattr(school, "school_license", None) or getattr(school, "licenseId", None)
                if lic and lic.expiryDate:
                    diff = (lic.expiryDate - today).days
                    _notify_admins_for_key(school, lic.licenseKey or "Primary License", diff, lic.expiryDate)

        elif user.role == "SUPER_ADMIN" or user.is_superuser:
            servers = LmsServer.objects.filter(status=LmsServer.Status.ACTIVE).select_related("school", "license")
            for srv in servers:
                exp = srv.expiryDate or (srv.license and srv.license.expiryDate)
                if not exp:
                    continue
                diff = (exp - today).days
                school_name = srv.school.school_name if srv.school else "School"
                key_display = srv.licenseKey or srv.serverName

                if srv.school:
                    _notify_admins_for_key(srv.school, key_display, diff, exp)

                if diff == 1:
                    title = "LMS License Expiring Soon"
                    msg = f"The LMS license key ({key_display}) for school '{school_name}' is due to expire tomorrow ({exp}). Please renew it to avoid service interruption."
                    if not Notification.objects.filter(user=user, title=title, message=msg, created_at__date=today).exists():
                        Notification.objects.create(
                            user=user,
                            title=title,
                            message=msg,
                            notification_type=Notification.NotificationType.WARNING,
                        )
                elif diff == 0:
                    title = "LMS License Expires Today"
                    msg = f"The LMS license key ({key_display}) for school '{school_name}' expires today ({exp}). It will stop working at the end of today."
                    if not Notification.objects.filter(user=user, title=title, message=msg, created_at__date=today).exists():
                        Notification.objects.create(
                            user=user,
                            title=title,
                            message=msg,
                            notification_type=Notification.NotificationType.WARNING,
                        )
                elif diff < 0:
                    title = "LMS License Expired"
                    msg = f"The LMS license key ({key_display}) for school '{school_name}' has expired. Access has been suspended. Please renew to restore service."
                    if not Notification.objects.filter(user=user, title=title, message=msg, created_at__date=today).exists():
                        Notification.objects.create(
                            user=user,
                            title=title,
                            message=msg,
                            notification_type=Notification.NotificationType.ERROR,
                        )
    except Exception as e:
        logger.error(f"Error checking LMS expiry notifications: {e}")


class DashboardNotificationsAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        _check_and_generate_lms_expiry_notifications(user)
        notifications = list(Notification.objects.filter(user=user).order_by("-created_at")[:15])

        if not notifications:
            created_notifs = []
            try:
                from super_admin.models import School, SchoolAdminProfile
                from school_admin.models import Teacher, Student, Class

                school = getattr(user, 'school_administered', None)
                if not school and hasattr(user, 'schools_administered'):
                    school = user.schools_administered.filter(is_active=True).first()
                if not school:
                    profile = SchoolAdminProfile.objects.filter(user=user).first()
                    if profile and profile.school:
                        school = profile.school

                if school:
                    t_count = Teacher.objects.filter(school=school).count()
                    s_count = Student.objects.filter(school=school).count()
                    c_count = Class.objects.filter(school=school).count()

                    if s_count > 0:
                        created_notifs.append(Notification.objects.create(
                            user=user,
                            title="Student Enrolment Active",
                            message=f"{s_count} students are currently enrolled in {school.school_name}.",
                            notification_type=Notification.NotificationType.INFO
                        ))
                    if t_count > 0:
                        created_notifs.append(Notification.objects.create(
                            user=user,
                            title="Teacher Roster Configured",
                            message=f"{t_count} teachers are active in your school portal.",
                            notification_type=Notification.NotificationType.INFO
                        ))
                    if c_count > 0:
                        created_notifs.append(Notification.objects.create(
                            user=user,
                            title="Academic Classes Ready",
                            message=f"{c_count} classes active for current academic session.",
                            notification_type=Notification.NotificationType.INFO
                        ))

                if not created_notifs:
                    created_notifs.append(Notification.objects.create(
                        user=user,
                        title="Welcome to LinguaLab",
                        message="Your portal notifications and school dashboard are now active.",
                        notification_type=Notification.NotificationType.INFO
                    ))
                notifications = created_notifs
            except Exception as e:
                logger.error(f"Error seeding dashboard notifications: {e}")

        serializer = NotificationSerializer(notifications, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def post(self, request):
        Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
        return Response({"status": "success"}, status=status.HTTP_200_OK)

    def delete(self, request):
        notif_id = request.query_params.get("id")
        if notif_id:
            Notification.objects.filter(user=request.user, id=notif_id).delete()
        else:
            Notification.objects.filter(user=request.user).delete()
        return Response({"status": "success"}, status=status.HTTP_200_OK)



class ValidationViewSet(viewsets.ViewSet):
    permission_classes = [IsAuthenticated, IsContentCreatorOrSuperAdmin]

    @action(detail=False, methods=["post"], url_path=r"(?P<experience_id>\d+)/run")
    def run_validation(self, request, experience_id=None):
        return self._run_and_save(request, experience_id)

    @action(detail=False, methods=["post"], url_path=r"(?P<experience_id>\d+)/refresh")
    def refresh_validation(self, request, experience_id=None):
        return self._run_and_save(request, experience_id)

    @action(detail=False, methods=["get"], url_path=r"(?P<experience_id>\d+)")
    def get_latest_report(self, request, experience_id=None):
        return self._get_report(experience_id)

    @action(detail=False, methods=["get"], url_path=r"report/(?P<experience_id>\d+)")
    def get_detailed_report(self, request, experience_id=None):
        return self._get_report(experience_id)

    def _get_report(self, experience_id):
        try:
            experience = Experience.objects.get(id=experience_id, is_deleted=False)
        except Experience.DoesNotExist:
            return Response({"error": "Experience not found."}, status=status.HTTP_404_NOT_FOUND)
            
        try:
            report = ValidationReport.objects.filter(experience=experience).latest("validated_at")
        except ValidationReport.DoesNotExist:
            return Response({"error": "Validation report has never been run for this experience."}, status=status.HTTP_404_NOT_FOUND)
            
        serializer = ValidationReportSerializer(report)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def _run_and_save(self, request, experience_id):
        try:
            experience = Experience.objects.get(id=experience_id, is_deleted=False)
        except Experience.DoesNotExist:
            return Response({"error": "Experience not found."}, status=status.HTTP_404_NOT_FOUND)
            
        from .validation_engine import run_validation_engine
        report_data = run_validation_engine(experience)
        
        report, created = ValidationReport.objects.get_or_create(experience=experience)
        report.results = report_data["results"]
        report.total_checks = report_data["counts"]["total_checks"]
        report.passed = report_data["counts"]["passed"]
        report.warnings = report_data["counts"]["warnings"]
        report.errors = report_data["counts"]["errors"]
        report.status = report_data["status"]
        report.validated_by = request.user
        report.save()
        
        serializer = ValidationReportSerializer(report)
        return Response(serializer.data, status=status.HTTP_200_OK)


class PreviewViewSet(viewsets.ViewSet):
    permission_classes = [IsAuthenticated, IsContentCreatorOrSuperAdmin]

    @action(detail=False, methods=["post"], url_path="start")
    def start(self, request):
        experience_id = request.data.get("experience_id")
        if not experience_id:
            return Response({"experience_id": ["This field is required."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            experience = Experience.objects.get(id=experience_id, is_deleted=False)
        except Experience.DoesNotExist:
            return Response({"error": "Experience not found."}, status=status.HTTP_404_NOT_FOUND)
            
        from content_studio.services.preview_service import get_experience_preview_payload
        payload = get_experience_preview_payload(experience, request)
        import uuid
        session_id = str(uuid.uuid4())
        return Response({"session_id": session_id, "payload": payload}, status=status.HTTP_200_OK)

    @action(detail=False, methods=["post"], url_path="restart")
    def restart(self, request):
        experience_id = request.data.get("experience_id")
        if not experience_id:
            return Response({"experience_id": ["This field is required."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            experience = Experience.objects.get(id=experience_id, is_deleted=False)
        except Experience.DoesNotExist:
            return Response({"error": "Experience not found."}, status=status.HTTP_404_NOT_FOUND)
            
        from content_studio.services.preview_service import get_experience_preview_payload
        payload = get_experience_preview_payload(experience, request)
        import uuid
        session_id = str(uuid.uuid4())
        return Response({"session_id": session_id, "payload": payload}, status=status.HTTP_200_OK)

    @action(detail=False, methods=["post"], url_path="stop")
    def stop(self, request):
        session_id = request.data.get("session_id")
        if not session_id:
            return Response({"session_id": ["This field is required."]}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"status": "stopped"}, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# Phase 7: Publish Center
# ---------------------------------------------------------------------------
DUPLICATE_VERSION_MESSAGE = "This version name already exists. Please enter a different name."


def used_version_names(experience):
    """
    The version names a new submission may not use: the builds the Super Admin approved. A name that is only waiting
    for approval, or was rejected, is not used yet, so the creator can change the lesson and submit it again with it.
    """
    return list(
        PublishVersion.objects.filter(published_package__experience=experience).values_list("version_number", flat=True)
    )


def version_name_used(experience, name):
    key = str(name).strip().lower()
    return any(str(used).strip().lower() == key for used in used_version_names(experience))


def package_name_taken_by(experience):
    """
    Another lesson that already owns this lesson's package name (the lesson title, trimmed, any case): one that is
    published (has a build), waiting for approval or approved. A draft with the same title does not own the name.
    """
    from django.db.models import Q
    title = (experience.title or "").strip()
    if not title:
        return None
    return (
        Experience.objects.filter(is_deleted=False, title__iexact=title)
        .exclude(pk=experience.pk)
        .filter(Q(status__in=["PENDING_APPROVAL", "APPROVED", "PUBLISHED"]) | Q(published_package__versions__isnull=False))
        .distinct()
        .first()
    )


def package_name_message(experience):
    return (f"A package named \"{(experience.title or '').strip()}\" already exists (published or waiting for approval). "
            "Rename this lesson in the Lesson Builder, then publish it again.")


def _parse_level(experience, raw):
    keep = tuple(v for v in (experience.pending_level, experience.level) if v)
    return parse_level(experience.experience_type, raw, keep=keep)


def _level_taken_by(experience, level):
    return level_taken_by(experience.grade, experience.experience_type, level, exclude_pk=experience.pk)


class PublishViewSet(viewsets.ViewSet):
    """
    POST /api/v1/content/publish/{experienceId}/   — run the pipeline
    GET  /api/v1/content/publish/{experienceId}/   — current publish status
    GET  /api/v1/content/publish/history/{experienceId}/ — full version history
    """
    permission_classes = [IsAuthenticated, IsContentCreatorOrSuperAdmin]

    def _get_experience(self, experience_id):
        try:
            return Experience.objects.get(id=experience_id, is_deleted=False)
        except Experience.DoesNotExist:
            return None

    def publish(self, request, experience_id=None):
        """POST /api/v1/content/publish/{experienceId}/"""
        experience = self._get_experience(experience_id)
        if not experience:
            return Response({"error": "Experience not found."}, status=status.HTTP_404_NOT_FOUND)

        version = request.data.get("version")  # optional
        release_notes = request.data.get("release_notes", "")

        # The package name (the lesson title) is used once: another lesson that is already published or waiting
        # for approval under the same name blocks this one
        if package_name_taken_by(experience):
            return Response({"error": package_name_message(experience), "code": "package_name_exists"},
                            status=status.HTTP_409_CONFLICT)

        # The level is normally set in the Lesson Builder (pending_level); a "level" in the request overrides it
        raw_level = request.data.get("level") if "level" in request.data else experience.pending_level
        level, level_error = _parse_level(experience, raw_level)
        if level_error:
            return Response({"error": level_error}, status=status.HTTP_400_BAD_REQUEST)
        if level is not None:
            taken = _level_taken_by(experience, level)
            if taken:
                return Response(
                    {"error": f"Level {level} is already used by '{taken.title}'. Choose another level."},
                    status=status.HTTP_409_CONFLICT,
                )

        from content_studio.validation_engine import run_validation_engine
        report_data = run_validation_engine(experience)
        if report_data["status"] == "FAILED":
            return Response(
                {"error": "Experience failed validation. Fix errors before publishing.", "validation_report": report_data},
                status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

        # Block publish if any screen has an empty canvas (no blocks)
        empty_screens = []
        for activity in experience.activities.all():
            for screen in activity.screens.all():
                elements = (screen.content or {}).get("elements", [])
                if not elements:
                    empty_screens.append({
                        "activity": activity.title or f"Activity {activity.id}",
                        "screen": screen.title or f"Screen {screen.id}",
                    })
        if empty_screens:
            return Response(
                {
                    "error": "Cannot publish: one or more screens have no content blocks.",
                    "empty_screens": empty_screens,
                },
                status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

        # Duplicate version check: an approved build keeps its name (trimmed, any case). A name that is only waiting
        # for approval or was rejected can be submitted again, e.g. after the lesson was changed.
        version = (str(version).strip() if version is not None else "") or "1.0"
        if version_name_used(experience, version):
            return Response({"error": DUPLICATE_VERSION_MESSAGE, "code": "version_exists"}, status=status.HTTP_409_CONFLICT)

        experience.status = "PENDING_APPROVAL"
        experience.pending_version = version
        experience.submitted_versions = [
            *(v for v in (experience.submitted_versions or []) if str(v).strip().lower() != version.lower()), version
        ]
        experience.pending_release_notes = release_notes
        experience.pending_level = level
        experience.save(update_fields=["status", "pending_version", "submitted_versions", "pending_release_notes", "pending_level"])

        # Alert Super Admins via Notification models
        try:
            from accounts.models import User
            from content_studio.models import Notification
            super_admins = User.objects.filter(role="SUPER_ADMIN")
            for admin in super_admins:
                Notification.objects.create(
                    user=admin,
                    title="New Approval Request",
                    message=f"Lesson '{experience.title}' (Version {experience.pending_version}) has been submitted for approval by {request.user.username}.",
                    notification_type=Notification.NotificationType.INFO
                )
        except Exception as e:
            print("Failed to create approval notifications:", e)

        return Response(
            {
                "message": "Experience submitted to Super Admin for approval.",
                "status": experience.status,
                "pending_version": experience.pending_version,
                "pending_release_notes": experience.pending_release_notes,
                "pending_level": experience.pending_level,
            },
            status=status.HTTP_200_OK
        )

    def status_view(self, request, experience_id=None):
        """GET /api/v1/content/publish/{experienceId}/"""
        experience = self._get_experience(experience_id)
        if not experience:
            return Response({"error": "Experience not found."}, status=status.HTTP_404_NOT_FOUND)

        used_versions = used_version_names(experience)  # the page warns about these before the button is pressed
        try:
            pkg = PublishedPackage.objects.get(experience=experience)
        except PublishedPackage.DoesNotExist:
            return Response(
                {"experience_id": experience.id, "status": experience.status, "published_package": None,
                 "used_versions": used_versions},
                status=status.HTTP_200_OK,
            )

        latest_version = pkg.versions.order_by("-published_at").first()
        return Response(
            {
                "experience_id": experience.id,
                "status": experience.status,
                "used_versions": used_versions,
                "published_package": PublishedPackageSerializer(pkg).data,
                "latest_version": PublishVersionSerializer(latest_version).data if latest_version else None,
            },
            status=status.HTTP_200_OK,
        )

    def history(self, request, experience_id=None):
        """GET /api/v1/content/publish/history/{experienceId}/"""
        experience = self._get_experience(experience_id)
        if not experience:
            return Response({"error": "Experience not found."}, status=status.HTTP_404_NOT_FOUND)

        try:
            pkg = PublishedPackage.objects.get(experience=experience)
        except PublishedPackage.DoesNotExist:
            return Response({"experience_id": experience.id, "versions": []}, status=status.HTTP_200_OK)

        versions = pkg.versions.order_by("-published_at")
        return Response(
            {"experience_id": experience.id, "versions": PublishVersionSerializer(versions, many=True).data},
            status=status.HTTP_200_OK,
        )

    def global_history(self, request):
        """GET /api/v1/content/publish/history/all/ — all published builds across all lessons"""
        from accounts.permissions import IsSuperAdmin, IsContentCreatorOrSuperAdminOrSchoolUser
        all_versions = (
            PublishVersion.objects
            .filter(published_package__experience__is_deleted=False)
            .select_related("published_package__experience__grade", "published_by")
            .order_by("-published_at")
        )
        data = []
        for v in all_versions:
            exp = v.published_package.experience if v.published_package else None
            entry = PublishVersionSerializer(v).data
            entry["experience_title"] = exp.title if exp else "—"
            entry["experience_id"] = exp.id if exp else None
            entry["experience_type"] = exp.experience_type if exp else None
            entry["grade_name"] = exp.grade.grade_name if exp and exp.grade else None
            data.append(entry)
        return Response({"versions": data}, status=status.HTTP_200_OK)

class PackageViewSet(viewsets.ViewSet):
    """
    GET  /api/v1/content/packages/{packageId}/           — metadata
    GET  /api/v1/content/packages/{packageId}/download/  — stream .elab
    POST /api/v1/content/packages/{packageId}/regenerate/ — re-run pipeline
    """
    permission_classes = [IsAuthenticated, IsContentCreatorOrSuperAdmin]

    def get_permissions(self):
        if self.action in ["download", "bulk_download"]:
            from accounts.permissions import IsAuthenticatedOrLMSClient
            return [IsAuthenticatedOrLMSClient()]
        return super().get_permissions()

    def _get_version(self, package_id):
        try:
            return PublishVersion.objects.select_related(
                "published_package__experience", "published_by"
            ).get(id=package_id)
        except PublishVersion.DoesNotExist:
            return None

    def retrieve(self, request, pk=None):
        """GET /api/v1/content/packages/{packageId}/"""
        version = self._get_version(pk)
        if not version:
            return Response({"error": "Package not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(PublishVersionSerializer(version).data)

    def download(self, request, pk=None):
        """
        GET /api/v1/content/packages/{packageId}/download/

        Deviation from PDF: PDF specifies POST for download.
        We use GET because this is a file retrieval (idempotent, cacheable).
        A GET with correct Content-Disposition is standard REST for file downloads.
        """
        import os
        from django.http import FileResponse

        version = self._get_version(pk)
        if not version:
            return Response({"error": "Package not found."}, status=status.HTTP_404_NOT_FOUND)

        if version.published_package.experience.status != "APPROVED":
            return Response({"error": "Only approved experience packages can be downloaded."}, status=status.HTTP_403_FORBIDDEN)

        file_path = version.file_path
        if not file_path or not os.path.exists(file_path):
            return Response(
                {
                    "error": "The .elab file is missing on disk. The database record is intact.",
                    "db_path": file_path,
                    "version_id": version.id,
                },
                status=status.HTTP_404_NOT_FOUND,
            )

        elab_filename = os.path.basename(file_path)
        zip_filename = elab_filename.replace('.elab', '.zip') if elab_filename.endswith('.elab') else f"{elab_filename}.zip"
        response = FileResponse(
            open(file_path, "rb"),
            content_type="application/zip",
        )
        response["Content-Disposition"] = f'attachment; filename="{zip_filename}"'
        response["X-Checksum-SHA256"] = version.checksum or ""
        return response

    def bulk_download(self, request):
        """
        POST /api/v1/content/packages/bulk-download/
        Takes JSON: {"version_ids": [id1, id2, ...]} or {"package_ids": [...]}
        Bundles approved packages into a single .zip file.
        """
        import io
        import os
        import zipfile
        from datetime import datetime
        from django.http import FileResponse

        version_ids = request.data.get("version_ids") or request.data.get("package_ids") or []
        if not isinstance(version_ids, list) or len(version_ids) == 0:
            return Response(
                {"error": "Please specify a list of package or version IDs to download."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Allow querying either by PublishVersion id or PublishedPackage id
        versions = list(
            PublishVersion.objects.filter(
                id__in=version_ids,
                published_package__experience__is_deleted=False
            ).select_related("published_package__experience")
        )

        if not versions:
            versions = list(
                PublishVersion.objects.filter(
                    published_package_id__in=version_ids,
                    published_package__experience__is_deleted=False
                ).select_related("published_package__experience")
            )

        if not versions:
            return Response({"error": "No matching package versions found."}, status=status.HTTP_404_NOT_FOUND)

        valid_versions = [v for v in versions if v.published_package.experience.status == "APPROVED"]
        if not valid_versions:
            return Response(
                {"error": "Only approved experience packages can be downloaded."},
                status=status.HTTP_403_FORBIDDEN
            )

        missing_files = []
        available_files = []
        for v in valid_versions:
            if v.file_path and os.path.exists(v.file_path):
                available_files.append(v)
            else:
                missing_files.append(v)

        if not available_files:
            return Response(
                {"error": "None of the selected package files are available on disk."},
                status=status.HTTP_404_NOT_FOUND
            )

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle_zip:
            added_names = set()
            for v in available_files:
                file_path = v.file_path
                elab_filename = os.path.basename(file_path)
                zip_filename = elab_filename.replace('.elab', '.zip') if elab_filename.endswith('.elab') else f"{elab_filename}.zip"
                target_arcname = zip_filename
                idx = 1
                while target_arcname in added_names:
                    name_base, ext = os.path.splitext(zip_filename)
                    target_arcname = f"{name_base}_{idx}{ext}"
                    idx += 1
                added_names.add(target_arcname)
                bundle_zip.write(file_path, arcname=target_arcname)

        buffer.seek(0)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        bundle_filename = f"englishlab_packages_bulk_{timestamp}.zip"
        response = FileResponse(buffer, content_type="application/zip")
        response["Content-Disposition"] = f'attachment; filename="{bundle_filename}"'
        response["X-Packages-Count"] = str(len(available_files))
        return response

    def preview_json(self, request, pk=None):
        """
        GET /api/v1/content/packages/{packageId}/preview-json/

        Opens the .elab zip archive and returns its contents (experience.json,
        manifest.json, metadata.json) merged into a single JSON response.
        Designed for content creator testing and inspection.
        """
        import os
        import zipfile
        import json

        version = self._get_version(pk)
        if not version:
            return Response({"error": "Package not found."}, status=status.HTTP_404_NOT_FOUND)

        file_path = version.file_path
        if not file_path or not os.path.exists(file_path):
            return Response(
                {
                    "error": "The .elab file is missing on disk.",
                    "db_path": file_path,
                    "version_id": version.id,
                },
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            result = {
                "package_meta": PublishVersionSerializer(version).data,
                "files_in_archive": [],
                "experience": None,
                "manifest": None,
                "metadata": None,
            }

            with zipfile.ZipFile(file_path, "r") as zf:
                result["files_in_archive"] = zf.namelist()
                for member in zf.namelist():
                    try:
                        data = json.loads(zf.read(member).decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        # Binary file – skip
                        continue
                    if "experience.json" in member:
                        result["experience"] = data
                    elif "manifest.json" in member:
                        result["manifest"] = data
                    elif "metadata.json" in member:
                        result["metadata"] = data

            return Response(result, status=status.HTTP_200_OK)

        except zipfile.BadZipFile:
            return Response(
                {"error": "The .elab file on disk is corrupted or not a valid ZIP archive."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        except Exception as exc:
            return Response(
                {"error": f"Failed to read package: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def regenerate(self, request, pk=None):
        """
        POST /api/v1/content/packages/{packageId}/regenerate/
        Re-runs the pipeline at the SAME version, bumps build number.
        """
        import os

        version = self._get_version(pk)
        if not version:
            return Response({"error": "Package not found."}, status=status.HTTP_404_NOT_FOUND)

        experience = version.published_package.experience
        fixed_version = version.version_number

        from content_studio.publish.publish_service import build_elab_package
        try:
            result = build_elab_package(
                experience=experience,
                version=fixed_version,
                release_notes=request.data.get("release_notes", ""),
                published_by=request.user,
                force_regenerate=True,
            )
        except ValueError as exc:
            args = exc.args[0] if exc.args else ()
            if isinstance(args, tuple) and args[0] == "VALIDATION_FAILED":
                report = args[1]
                return Response(
                    {"error": "Experience failed validation.", "validation_report": report},
                    status=status.HTTP_422_UNPROCESSABLE_ENTITY,
                )
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except RuntimeError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        new_version_obj = result["version_obj"]
        return Response(
            {
                "message": "Package regenerated successfully.",
                "version_id": new_version_obj.id,
                "version": result["version"],
                "build_number": result["build_number"],
                "checksum": result["checksum"],
                "size": result["size"],
                "download_url": new_version_obj.download_url,
            },
            status=status.HTTP_200_OK,
        )


class AIGenerateView(APIView):
    """
    POST /api/v1/cms/ai-generate/
    AI Content Assistant utilizing Google Gemini API (gemini-1.5-flash) to auto-generate structured screen content.
    """
    permission_classes = [IsAuthenticated, IsContentCreatorOrSuperAdmin]

    def post(self, request):
        topic = request.data.get("topic")
        target_level = request.data.get("target_level")
        content_type = request.data.get("content_type")

        if not topic or not target_level or not content_type:
            return Response(
                {"error": "Missing required fields: topic, target_level, and content_type are required."},
                status=status.HTTP_400_BAD_REQUEST
            )

        allowed_types = [
            "quiz", "fill_in_blanks", "full_screen", "remedial",
            "dictation", "sequence_audio", "quiz_listening",
            "roleplay_simulation", "functional_reading",
            "pronunciation", "reading_passage", "match",
            "flashcards", "wordsearch", "fill_blank",
            "writing_prompt", "sentence_builder", "grammar_correction",
            "true_false", "drag_drop"
        ]
        if content_type not in allowed_types:
            return Response(
                {"error": f"Invalid content_type. Allowed choices are: {', '.join(allowed_types)}"},
                status=status.HTTP_400_BAD_REQUEST
            )

        from .services.ai_service import generate_ai_content
        try:
            result = generate_ai_content(topic, target_level, content_type)
            return Response(result, status=status.HTTP_200_OK)
        except ValueError as ve:
            return Response({"error": str(ve)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({"error": f"AI generation failed: {str(e)}"}, status=status.HTTP_502_BAD_GATEWAY)


class SuperAdminExperienceViewSet(viewsets.ViewSet):
    permission_classes = [IsAuthenticated, IsSuperAdmin]

    def list(self, request):
        """GET /api/v1/super-admin/experiences/"""
        status_param = request.query_params.get("status")
        grade_param = request.query_params.get("grade")
        queryset = Experience.objects.filter(is_deleted=False).select_related("grade", "created_by")
        if status_param:
            queryset = queryset.filter(status=status_param)
        else:
            # By default or if none, list experiences that are not draft
            queryset = queryset.exclude(status="DRAFT")
        if grade_param:
            queryset = queryset.filter(grade_id=grade_param)

        # The lessons that still need a decision come first: waiting for approval, then rejected, then the rest;
        # approved lessons go to the back. Inside each group the most recently updated comes first.
        from django.db.models import Case, IntegerField, Value, When
        queryset = queryset.annotate(
            queue_rank=Case(
                When(status="PENDING_APPROVAL", then=Value(0)),
                When(status="REJECTED", then=Value(1)),
                When(status__in=["APPROVED", "PUBLISHED"], then=Value(3)),
                default=Value(2),
                output_field=IntegerField(),
            )
        ).order_by("queue_rank", "-updated_at", "-id")

        # Serializer
        serializer = ExperienceSerializer(queryset, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        """POST /api/v1/super-admin/experiences/{id}/approve/"""
        try:
            experience = Experience.objects.get(id=pk, is_deleted=False)
        except Experience.DoesNotExist:
            return Response({"error": "Experience not found."}, status=status.HTTP_404_NOT_FOUND)

        # The level may have been taken by another lesson since this one was submitted
        if experience.pending_level is not None:
            taken = _level_taken_by(experience, experience.pending_level)
            if taken:
                return Response(
                    {"error": f"Level {experience.pending_level} is already used by '{taken.title}'. "
                              "Ask the creator to submit again with another level."},
                    status=status.HTTP_409_CONFLICT,
                )

        # Generate the final .elab package zip file
        from content_studio.publish.publish_service import build_elab_package
        try:
            result = build_elab_package(
                experience=experience,
                version=experience.pending_version or "1.0",
                release_notes=experience.pending_release_notes or "",
                published_by=request.user,
            )
        except ValueError as exc:
            args = exc.args[0] if exc.args else ()
            if isinstance(args, tuple) and args[0] == "VALIDATION_FAILED":
                report = args[1]
                return Response(
                    {"error": "Experience failed validation. Fix errors before approving.", "validation_report": report},
                    status=status.HTTP_422_UNPROCESSABLE_ENTITY,
                )
            if isinstance(args, tuple) and args[0] == "DUPLICATE_VERSION":
                return Response({"error": DUPLICATE_VERSION_MESSAGE, "code": "version_exists"}, status=status.HTTP_409_CONFLICT)
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except RuntimeError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        # Clear pending metadata
        experience.pending_version = None
        experience.pending_release_notes = None
        experience.review_remark = None
        update_fields = ["pending_version", "pending_release_notes", "review_remark", "pending_level"]
        if experience.pending_level is not None:
            experience.level = experience.pending_level
            update_fields.append("level")
        experience.pending_level = None
        experience.save(update_fields=update_fields)

        # Notify Content Creator
        if experience.created_by:
            try:
                from content_studio.models import Notification
                Notification.objects.create(
                    user=experience.created_by,
                    title="Experience Approved",
                    message=f"Your lesson '{experience.title}' (Version {result['version']}) has been approved and published.",
                    notification_type=Notification.NotificationType.INFO,
                )
            except Exception as e:
                print("Failed to create approval notification:", e)

        version_obj = result["version_obj"]
        response_data = {
            "message": "Experience approved and package generated successfully.",
            "package_id": version_obj.published_package_id,
            "version_id": version_obj.id,
            "version": result["version"],
            "build_number": result["build_number"],
            "size": result["size"],
            "checksum": result["checksum"],
            "elab_filename": result["elab_filename"],
            "download_url": version_obj.download_url,
            "published_at": version_obj.published_at,
            "status": "APPROVED",
        }
        return Response(response_data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        """POST /api/v1/super-admin/experiences/{id}/reject/"""
        try:
            experience = Experience.objects.get(id=pk, is_deleted=False)
        except Experience.DoesNotExist:
            return Response({"error": "Experience not found."}, status=status.HTTP_404_NOT_FOUND)

        remark = request.data.get("review_remark", "")
        experience.status = "REJECTED"
        experience.review_remark = remark
        experience.pending_version = None
        experience.pending_release_notes = None
        experience.save(update_fields=["status", "review_remark", "pending_version", "pending_release_notes"])

        # Notify Content Creator
        if experience.created_by:
            try:
                from content_studio.models import Notification
                Notification.objects.create(
                    user=experience.created_by,
                    title="Experience Rejected",
                    message=f"Your lesson '{experience.title}' was reviewed and returned with feedback: {remark or 'No remark provided.'}",
                    notification_type=Notification.NotificationType.WARNING,
                )
            except Exception as e:
                print("Failed to create rejection notification:", e)

        return Response(
            {
                "message": "Experience rejected successfully.",
                "status": experience.status,
                "review_remark": remark,
            },
            status=status.HTTP_200_OK
        )

