"""
Payments Views
Handles M-Pesa STK push, callbacks, and manual payment verification
"""
import json
import logging
from django.shortcuts import render, redirect
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.utils import timezone

from payments.models import Payment, SiteSettings
from payments.mpesa import stk_push, check_payment_status

logger = logging.getLogger(__name__)


def get_till_number():
    """Get the current M-Pesa till from DB (admin can change it anytime)."""
    return SiteSettings.get_settings().mpesa_till_number


@require_POST
def initiate_payment(request):
    """Start an STK push payment."""
    phone = request.POST.get('phone', '').strip()
    payment_type = request.POST.get('payment_type', '')  # 'landlord' or 'tenant'
    email = request.POST.get('email', '').strip()

    if not phone or payment_type not in ('landlord', 'tenant'):
        return JsonResponse({'success': False, 'error': 'Invalid request'})

    site = SiteSettings.get_settings()
    amount = site.landlord_fee if payment_type == 'landlord' else site.tenant_fee

    # Create pending payment record
    payment = Payment.objects.create(
        payment_type=payment_type,
        user_phone=phone,
        user_email=email,
        amount=amount,
        status='pending',
    )

    # Initiate STK push
    result = stk_push(
        phone_number=phone,
        amount=amount,
        account_reference=f'NH-{payment.id}',
        description=f'Nakuru Houses {"Landlord" if payment_type == "landlord" else "Tenant"} subscription'
    )

    if result.get('success'):
        payment.notes = result.get('checkout_request_id', '')
        payment.save()
        return JsonResponse({
            'success': True,
            'payment_id': payment.id,
            'checkout_request_id': result.get('checkout_request_id'),
            'message': result.get('message'),
        })
    else:
        # STK failed - show manual payment option
        return JsonResponse({
            'success': False,
            'payment_id': payment.id,
            'show_manual': True,
            'till_number': site.mpesa_till_number,
            'amount': amount,
            'error': result.get('error'),
        })


@require_POST
def check_payment(request):
    """Poll payment status - called by frontend every few seconds."""
    payment_id = request.POST.get('payment_id')
    checkout_request_id = request.POST.get('checkout_request_id', '')

    try:
        payment = Payment.objects.get(id=payment_id)
    except Payment.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'Payment not found'})

    if payment.status == 'confirmed':
        return JsonResponse({'success': True, 'confirmed': True})

    # Check with Safaricom
    if checkout_request_id:
        result = check_payment_status(checkout_request_id)
        if result.get('success'):
            payment.confirm()
            _activate_user_after_payment(payment)
            return JsonResponse({'success': True, 'confirmed': True})

    return JsonResponse({'success': True, 'confirmed': False})


@require_POST
def manual_verify(request):
    """Landlord/tenant submits M-Pesa code manually for admin to verify."""
    payment_id = request.POST.get('payment_id')
    mpesa_code = request.POST.get('mpesa_code', '').strip().upper()

    if not mpesa_code or len(mpesa_code) < 8:
        return JsonResponse({'success': False, 'error': 'Enter a valid M-Pesa transaction code'})

    try:
        payment = Payment.objects.get(id=payment_id)
    except Payment.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'Payment record not found'})

    payment.mpesa_code = mpesa_code
    payment.notes = f'{payment.notes}\nManual code submitted: {mpesa_code}'
    payment.save()

    # Auto-confirm for now (in production you'd verify with Safaricom)
    payment.confirm()
    _activate_user_after_payment(payment)

    return JsonResponse({'success': True, 'confirmed': True})


def _activate_user_after_payment(payment):
    """Activate landlord or tenant account after payment is confirmed."""
    if payment.payment_type == 'landlord':
        from landlords.models import Landlord
        try:
            landlord = Landlord.objects.get(email=payment.user_email)
            landlord.is_active = True
            landlord.save()
        except Landlord.DoesNotExist:
            pass
    elif payment.payment_type == 'tenant':
        from tenants.models import Tenant
        try:
            tenant = Tenant.objects.get(email=payment.user_email)
            tenant.is_active = True
            tenant.save()
        except Tenant.DoesNotExist:
            pass


@csrf_exempt
def mpesa_callback(request):
    """Receives callback from Safaricom after payment."""
    if request.method != 'POST':
        return JsonResponse({'ResultCode': 1, 'ResultDesc': 'Failed'})

    try:
        data = json.loads(request.body)
        callback = data.get('Body', {}).get('stkCallback', {})
        result_code = callback.get('ResultCode')
        checkout_request_id = callback.get('CheckoutRequestID', '')

        # Find the payment by checkout request ID
        try:
            payment = Payment.objects.get(notes__contains=checkout_request_id)
            if result_code == 0:
                # Extract M-Pesa receipt number
                items = callback.get('CallbackMetadata', {}).get('Item', [])
                for item in items:
                    if item.get('Name') == 'MpesaReceiptNumber':
                        payment.mpesa_code = item.get('Value', '')
                        break
                payment.confirm()
                _activate_user_after_payment(payment)
            else:
                payment.status = 'failed'
                payment.save()
        except Payment.DoesNotExist:
            logger.warning(f'Payment not found for checkout: {checkout_request_id}')

    except Exception as e:
        logger.error(f'Callback processing error: {e}')

    return JsonResponse({'ResultCode': 0, 'ResultDesc': 'Success'})
