from django.urls import path

from . import views

app_name = "mypipeline"

urlpatterns = [
    path("", views.index, name="index"),
    path("upload/<uuid:draft_id>/", views.upload, name="upload"),
    path("upload/<uuid:draft_id>/delete/", views.delete_attachment, name="delete_attachment"),
    path("refine/<uuid:draft_id>/", views.refine, name="refine"),
    path("promote/<uuid:draft_id>/", views.promote, name="promote"),
    # Stage navigator endpoints
    path("note/<str:stage>/<str:slug>/<str:filename>/", views.note_file, name="note_file"),
    path("item/<str:stage>/<str:slug>/", views.item_detail, name="item_detail"),
    path("feedback/<str:stage>/<str:slug>/", views.add_feedback, name="add_feedback"),
    path("approve/<str:slug>/", views.approve_item, name="approve_item"),
    path("reject/<str:slug>/",  views.reject_item,  name="reject_item"),
    path("reorder/", views.reorder_un_researched, name="reorder"),
    path("delete/<str:stage>/<str:slug>/", views.delete_item, name="delete_item"),
    path("hold/<str:slug>/", views.toggle_hold, name="toggle_hold"),
    path("launch/<str:slug>/", views.session_launcher, name="session_launcher"),
    # Fan-out launcher — Phase 1.5 parallel agent spawn (feature-flagged).
    path("launch-agent/<str:slug>/", views.launch_agent, name="launch_agent"),
    path("running-agents/", views.running_agents, name="running_agents"),
    path("agent-log/<str:slug>/", views.agent_log, name="agent_log"),
    path("backlog/<str:slug>/", views.toggle_backlog, name="toggle_backlog"),
    # QA gate endpoints (Components 5 + 7) — see plan
    # C:\Users\Administrator\.claude\plans\i-am-confused-again-foamy-squid.md
    path("qa-approve/<str:slug>/", views.qa_approve, name="qa_approve"),
    path("qa-override/<str:slug>/", views.qa_override, name="qa_override"),
    path("qa-reject/<str:slug>/", views.qa_reject, name="qa_reject"),
    # Interactive QA checklist page (linked from QA email body)
    path("qa/<str:slug>/", views.qa_checklist, name="qa_checklist"),
    # One-click QA prep — worktree + per-item dev server ("Prepare my test")
    path("qa-prep/<str:slug>/start/", views.qa_prep_start, name="qa_prep_start"),
    path("qa-prep/<str:slug>/status/", views.qa_prep_status, name="qa_prep_status"),
    path("qa-prep/<str:slug>/stop/", views.qa_prep_stop, name="qa_prep_stop"),
    path("confirm-prod-deployed/<str:slug>/", views.confirm_prod_deployed,
         name="confirm_prod_deployed"),
    path("reject-after-qa/<str:slug>/", views.reject_after_qa, name="reject_after_qa"),
    path("resume-merge/<str:slug>/", views.resume_merge, name="resume_merge"),
    path("force-relaunch/<str:slug>/", views.force_relaunch, name="force_relaunch"),
    path("force-complete/<str:slug>/", views.force_complete, name="force_complete"),
    path(
        "api/answer-question/<str:slug>/<str:question_id>/",
        views.answer_question,
        name="answer_question",
    ),
    # Cron endpoints — triggered by the Z:\app scheduler runners (localhost +
    # shared secret). Run the pipeline back-half inside the web process so it
    # imports the project correctly (the scheduler's system-Python can't).
    path("cron/process-tester-approved/", views.cron_process_tester_approved,
         name="cron_process_tester_approved"),
    path("cron/reconcile-agents/", views.cron_reconcile_agents,
         name="cron_reconcile_agents"),
]
