from django.urls import path

from . import views

app_name = "accounting"

urlpatterns = [
    path("", views.accounting_page, name="page"),
    path("api/new/", views.new_conversation, name="new_conversation"),
    path("api/<int:conv_id>/", views.chat_api, name="chat_api"),
    path("api/<int:conv_id>/messages/", views.conversation_messages, name="messages"),
    path("api/<int:conv_id>/delete/", views.delete_conversation, name="delete"),
]
