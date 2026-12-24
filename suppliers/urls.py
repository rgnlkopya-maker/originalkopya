from django.urls import path
from . import account, views

urlpatterns = [
    path("", views.supplier_list, name="supplier_list"),
    path("hizli-ekle/", views.supplier_quick_add, name="supplier_quick_add"),
    path("<int:pk>/cari/", account.supplier_account, name="supplier_account"),
    path("<int:pk>/cari/son-alis/", account.supplier_last_price, name="supplier_last_price"),
    path("<int:pk>/", views.supplier_detail, name="supplier_detail"),
    path("<int:pk>/duzenle/", views.supplier_edit, name="supplier_edit"),
    path("<int:pk>/sil/", views.supplier_delete, name="supplier_delete"),
]
