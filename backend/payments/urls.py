from django.urls import path

from . import views

urlpatterns = [
    path("health/", views.health, name="health"),
    path("accounts/", views.account_list, name="account-list"),
    path("accounts/<slug:slug>/", views.account_detail, name="account-detail"),
    path("pix/payments/", views.create_pix_payment, name="pix-payment-create"),
    path("pix/payments/list/", views.payment_list, name="pix-payment-list"),
    path("outbox/", views.outbox_list, name="outbox-list"),
    path("outbox/drain/", views.outbox_drain, name="outbox-drain"),
    path("demo/reset/", views.demo_reset, name="demo-reset"),
]
