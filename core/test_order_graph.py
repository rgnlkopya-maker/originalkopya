from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils.translation import override

from .models import Order, OrderEvent


class OrderGraphTests(TestCase):
    @patch("core.signals_qr.ensure_order_qr")
    def test_turkish_percent_text_and_css_widths_on_both_graph_levels(self, _qr):
        manager = get_user_model().objects.create_user("graph-manager")
        manager.groups.add(Group.objects.get_or_create(name="mudur")[0])
        self.client.force_login(manager)
        for stage, value in [
            ("dikim_durum", "basladi"),
            ("dikim_durum", "bitti"),
            ("kesim_durum", "basladi"),
        ]:
            order = Order.objects.create(siparis_tipi="SERI")
            OrderEvent.objects.create(order=order, stage=stage, value=value, user=manager.username)

        with override("tr"):
            overview = self.client.get(reverse("order_list"), {"graph_view": "1"})
            detail = self.client.get(
                reverse("order_list"), {"graph_view": "1", "graph_stage": "sewing"}
            )

        self.assertContains(overview, '<div class="stage-bar-percent">%66,7</div>')
        self.assertContains(overview, '<div class="stage-bar" style="width:66.7%"></div>')
        self.assertContains(overview, '<div class="stage-bar" style="width:33.3%"></div>')
        self.assertContains(overview, '<div class="stage-bar" style="width:0.0%"></div>')
        self.assertContains(detail, '<div class="stage-bar-percent">%50,0</div>', count=2)
        self.assertContains(detail, '<div class="stage-bar" style="width:50.0%"></div>', count=2)
