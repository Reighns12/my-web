from django.urls import path
from payments import views

app_name = 'payments'

urlpatterns = [
    path('initiate/', views.initiate_payment, name='initiate'),
    path('check/', views.check_payment, name='check'),
    path('manual-verify/', views.manual_verify, name='manual_verify'),
    path('mpesa/callback/', views.mpesa_callback, name='mpesa_callback'),
]
