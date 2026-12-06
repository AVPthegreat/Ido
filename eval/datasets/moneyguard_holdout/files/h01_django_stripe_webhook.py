import json

from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt

from orders.models import Order


@csrf_exempt
def stripe_webhook_view(request):
    event = json.loads(request.body)
    if event["type"] == "payment_intent.succeeded":
        intent = event["data"]["object"]
        Order.objects.filter(payment_intent=intent["id"]).update(status="paid")
    return HttpResponse(status=200)
