from decimal import Decimal

from django.conf import settings
from django.db import models, transaction
from django.db.models.signals import post_save, pre_delete
from django.dispatch import receiver
from core.models import Order, OrderEvent, ProductCost, UrunKod

CURRENCY_CHOICES = [("TRY", "TL"), ("USD", "USD")]

class ExchangeRate(models.Model):
    rate_date=models.DateField(unique=True); usd_try=models.DecimalField(max_digits=12,decimal_places=6); eur_try=models.DecimalField(max_digits=12,decimal_places=6,default=1); gbp_try=models.DecimalField(max_digits=12,decimal_places=6,default=1); source_date=models.CharField(max_length=20,blank=True,default=""); fetched_at=models.DateTimeField(auto_now=True)
    class Meta: ordering=["-rate_date"]
    @classmethod
    def latest_usd_try(cls):
        obj=cls.objects.order_by("-rate_date","-fetched_at").first(); return obj.usd_try if obj else Decimal("1")
    def __str__(self): return f"{self.rate_date} USD/TRY {self.usd_try}"

class PriceListSettings(models.Model):
    profit_rate=models.DecimalField(max_digits=7,decimal_places=2,default=0)
    discount_rate=models.DecimalField(max_digits=7,decimal_places=2,default=0)
    monthly_term_rate=models.DecimalField(max_digits=7,decimal_places=2,default=0)
    usd_try=models.DecimalField(max_digits=12,decimal_places=6,default=1)
    eur_try=models.DecimalField(max_digits=12,decimal_places=6,default=1)
    gbp_try=models.DecimalField(max_digits=12,decimal_places=6,default=1)
    rate_source=models.CharField(max_length=30,default="TCMB")
    rate_source_date=models.CharField(max_length=20,blank=True,default="")
    rate_checked_at=models.DateTimeField(null=True,blank=True)
    updated_at=models.DateTimeField(auto_now=True)

    @classmethod
    def get_solo(cls):
        latest=ExchangeRate.objects.order_by("-rate_date","-fetched_at").first()
        defaults={}
        if latest:
            defaults={"usd_try":latest.usd_try,"eur_try":latest.eur_try,"gbp_try":latest.gbp_try,"rate_source":"TCMB","rate_source_date":latest.source_date,"rate_checked_at":latest.fetched_at}
        obj,_=cls.objects.get_or_create(pk=1,defaults=defaults)
        return obj

    def __str__(self):return "Fiyat Listesi Ayarları"


def to_try(amount,currency):
    amount=amount or Decimal("0"); return amount*ExchangeRate.latest_usd_try() if currency=="USD" else amount

def amount_to_try(amount,currency,usd_try):
    if amount is None:return None
    amount=Decimal(amount); return amount*usd_try if currency=="USD" and usd_try else (None if currency=="USD" else amount)

class OrderFinancialSnapshot(models.Model):
    order=models.OneToOneField(Order,on_delete=models.CASCADE,related_name="financial_snapshot"); usd_try=models.DecimalField(max_digits=12,decimal_places=6,null=True,blank=True); satis_fiyati=models.DecimalField(max_digits=14,decimal_places=2,null=True,blank=True); satis_para_birimi=models.CharField(max_length=3,default="TRY"); satis_tl=models.DecimalField(max_digits=16,decimal_places=2,null=True,blank=True); maliyet_tl=models.DecimalField(max_digits=16,decimal_places=2,null=True,blank=True); beklenen_kar_tl=models.DecimalField(max_digits=16,decimal_places=2,null=True,blank=True); beklenen_kar_orani=models.DecimalField(max_digits=8,decimal_places=2,null=True,blank=True); created_at=models.DateTimeField(auto_now_add=True)
    def __str__(self): return f"{self.order.siparis_numarasi} - siparis gunu finans"

class ShipmentFinancialSnapshot(models.Model):
    order=models.OneToOneField(Order,on_delete=models.CASCADE,related_name="shipment_financial_snapshot"); usd_try=models.DecimalField(max_digits=12,decimal_places=6,null=True,blank=True); satis_fiyati=models.DecimalField(max_digits=14,decimal_places=2,null=True,blank=True); satis_para_birimi=models.CharField(max_length=3,default="TRY"); satis_tl=models.DecimalField(max_digits=16,decimal_places=2,null=True,blank=True); urun_maliyeti_tl=models.DecimalField(max_digits=16,decimal_places=2,null=True,blank=True); sevkiyat_ekstra_maliyet_tl=models.DecimalField(max_digits=16,decimal_places=2,default=0); toplam_maliyet_tl=models.DecimalField(max_digits=16,decimal_places=2,null=True,blank=True); gerceklesen_kar_tl=models.DecimalField(max_digits=16,decimal_places=2,null=True,blank=True); gerceklesen_kar_orani=models.DecimalField(max_digits=8,decimal_places=2,null=True,blank=True); notlar=models.TextField(blank=True,default=""); created_at=models.DateTimeField(auto_now_add=True)
    eur_try = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    gbp_try = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    fx_reference_date = models.DateField(null=True, blank=True)

    def __str__(self): return f"{self.order.siparis_numarasi} - sevkiyat gunu finans"

# LEGACY: Eski siparis finans signal'i pasif tutuluyor.
# Aktif finans senkronizasyonu product_cards/signals.py icindeki
# sync_order_financial_snapshot tarafindan yapiliyor.
def create_order_financial_snapshot(sender,instance,created,**kwargs):
    if not created:return
    rate_obj=ExchangeRate.objects.order_by("-rate_date","-fetched_at").first(); usd_try=rate_obj.usd_try if rate_obj else None
    satis=instance.satis_fiyati; curr=instance.para_birimi or "TRY"; satis_tl=amount_to_try(satis,curr,usd_try) if satis is not None else None
    pc=ProductCost.objects.filter(urun_kodu__iexact=instance.urun_kodu or "",is_active=True).first()
    effective=None; cost_currency=instance.maliyet_para_birimi or "TRY"
    if instance.maliyet_override is not None:
        effective=Decimal(instance.maliyet_override)
    elif instance.maliyet_uygulanan is not None and Decimal(instance.maliyet_uygulanan or 0)!=0:
        effective=Decimal(instance.maliyet_uygulanan)
    elif pc is not None:
        effective=Decimal(pc.maliyet); cost_currency=pc.para_birimi or "TRY"
        Order.objects.filter(pk=instance.pk).update(maliyet_uygulanan=pc.maliyet,maliyet_para_birimi=cost_currency)
    maliyet_tl=None
    if effective is not None:maliyet_tl=amount_to_try(max(Decimal("0"), effective+Decimal(instance.ekstra_maliyet or 0)-Decimal(instance.maliyet_indirimi or 0)),cost_currency,usd_try)
    kar=satis_tl-maliyet_tl if satis_tl is not None and maliyet_tl is not None else None; oran=kar/satis_tl*100 if kar is not None and satis_tl else None
    OrderFinancialSnapshot.objects.get_or_create(order=instance,defaults={"usd_try":usd_try,"satis_fiyati":satis,"satis_para_birimi":curr,"satis_tl":satis_tl.quantize(Decimal('.01')) if satis_tl is not None else None,"maliyet_tl":maliyet_tl.quantize(Decimal('.01')) if maliyet_tl is not None else None,"beklenen_kar_tl":kar.quantize(Decimal('.01')) if kar is not None else None,"beklenen_kar_orani":oran.quantize(Decimal('.01')) if oran is not None else None})

@receiver(post_save,sender=OrderEvent)
def create_shipment_financial_snapshot(sender,instance,created,**kwargs):
    if not created or instance.stage!="sevkiyat_durum" or instance.value!="gonderildi":return
    order=instance.order
    if ShipmentFinancialSnapshot.objects.filter(order=order).exists():return
    from .shipment_fx import convert_shipment_sale, rates_for_shipment_day, shipment_day

    day = shipment_day(instance.timestamp)
    rates = rates_for_shipment_day(day)
    usd = rates["usd_try"]
    satis = Decimal(order.satis_fiyati) if order.satis_fiyati is not None else None
    curr = order.para_birimi or "TRY"
    satis_tl = convert_shipment_sale(satis, curr, rates)
    pc = ProductCost.objects.filter(urun_kodu__iexact=order.urun_kodu or "", is_active=True).first()
    if order.maliyet_override is not None:cost=Decimal(order.maliyet_override);cc=order.maliyet_para_birimi or "TRY"
    elif pc:cost=Decimal(pc.maliyet);cc=pc.para_birimi or "TRY"
    elif order.maliyet_uygulanan is not None:cost=Decimal(order.maliyet_uygulanan);cc=order.maliyet_para_birimi or "TRY"
    else:cost=None;cc="TRY"
    ct=amount_to_try(cost,cc,usd);extra=amount_to_try(Decimal(order.ekstra_maliyet or 0),cc,usd) or Decimal("0");discount=amount_to_try(Decimal(order.maliyet_indirimi or 0),cc,usd) or Decimal("0");total=max(Decimal("0"),ct+extra-discount) if ct is not None else None;kar=satis_tl-total if satis_tl is not None and total is not None else None;oran=kar/satis_tl*100 if kar is not None and satis_tl else None
    ShipmentFinancialSnapshot.objects.create(order=order,usd_try=usd,eur_try=rates["eur_try"],gbp_try=rates["gbp_try"],fx_reference_date=day,satis_fiyati=satis,satis_para_birimi=curr,satis_tl=satis_tl.quantize(Decimal('.01')) if satis_tl is not None else None,urun_maliyeti_tl=ct.quantize(Decimal('.01')) if ct is not None else None,sevkiyat_ekstra_maliyet_tl=extra.quantize(Decimal('.01')),toplam_maliyet_tl=total.quantize(Decimal('.01')) if total is not None else None,gerceklesen_kar_tl=kar.quantize(Decimal('.01')) if kar is not None else None,gerceklesen_kar_orani=oran.quantize(Decimal('.01')) if oran is not None else None)

class ProductCard(models.Model):
    price_list_active=models.BooleanField(default=True)
    urun=models.OneToOneField(UrunKod,on_delete=models.CASCADE,related_name="product_card"); aciklama=models.TextField(blank=True,default=""); image_url=models.URLField(blank=True,default=""); finansman_maliyeti=models.DecimalField(max_digits=14,decimal_places=2,default=0); finansman_para_birimi=models.CharField(max_length=3,choices=CURRENCY_CHOICES,default="TRY"); nakis_maliyeti=models.DecimalField(max_digits=14,decimal_places=2,default=0); nakis_para_birimi=models.CharField(max_length=3,choices=CURRENCY_CHOICES,default="TRY"); genel_gider=models.DecimalField(max_digits=14,decimal_places=2,default=0); genel_gider_para_birimi=models.CharField(max_length=3,choices=CURRENCY_CHOICES,default="TRY"); iscilik_maliyeti=models.DecimalField(max_digits=14,decimal_places=2,default=0); iscilik_para_birimi=models.CharField(max_length=3,choices=CURRENCY_CHOICES,default="TRY"); paketleme_maliyeti=models.DecimalField(max_digits=14,decimal_places=2,default=0); paketleme_para_birimi=models.CharField(max_length=3,choices=CURRENCY_CHOICES,default="TRY"); diger_maliyet=models.DecimalField(max_digits=14,decimal_places=2,default=0); diger_maliyet_para_birimi=models.CharField(max_length=3,choices=CURRENCY_CHOICES,default="TRY"); created_at=models.DateTimeField(auto_now_add=True); updated_at=models.DateTimeField(auto_now=True)
    @property
    def malzeme_maliyeti(self):return sum((u.satir_maliyeti for u in self.materials.select_related("material").all()),Decimal("0"))
    @property
    def finansman_maliyeti_tl(self):return to_try(self.finansman_maliyeti,self.finansman_para_birimi)
    @property
    def nakis_maliyeti_tl(self):return to_try(self.nakis_maliyeti,self.nakis_para_birimi)
    @property
    def genel_gider_tl(self):return to_try(self.genel_gider,self.genel_gider_para_birimi)
    @property
    def iscilik_maliyeti_tl(self):return to_try(self.iscilik_maliyeti,self.iscilik_para_birimi)
    @property
    def paketleme_maliyeti_tl(self):return to_try(self.paketleme_maliyeti,self.paketleme_para_birimi)
    @property
    def toplam_maliyet(self):return self.malzeme_maliyeti+self.finansman_maliyeti_tl+self.nakis_maliyeti_tl+self.genel_gider_tl+self.iscilik_maliyeti_tl+self.paketleme_maliyeti_tl
    def __str__(self):return f"Ürün Kartı - {self.urun.kod}"

class Warehouse(models.Model):
    kod=models.CharField(max_length=20,unique=True)
    ad=models.CharField(max_length=80)
    aktif=models.BooleanField(default=True)
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta: ordering=["ad"]
    def __str__(self): return self.ad

class Material(models.Model):
    UNIT_CHOICES=[("M","Metre"),("ADET","Adet"),("KG","Kilogram"),("GR","Gram"),("DIZI","Dizi"),("DESTE","Deste"),("TOP","Top"),("BAG","Bağ"),("PAKET","Paket")]; CATEGORY_CHOICES=[("KUMAS","Kumaş"),("TUL","Tül"),("DANTEL","Dantel"),("ASTAR","Astar"),("TAS","Taş / Boncuk"),("FERMUAR","Aksesuar"),("DIGER","Diğer")]; USAGE_STAGE_CHOICES=[("KESIM","Kesim Malzemesi"),("SUSLEME","Süsleme Malzemesi")]
    # ASTAR remains a legacy category so existing records retain their meaning.
    SELECTABLE_CATEGORY_CHOICES = [choice for choice in CATEGORY_CHOICES if choice[0] != "ASTAR"]
    kod=models.CharField(max_length=80,unique=True); ad=models.CharField(max_length=160); kategori=models.CharField(max_length=20,choices=CATEGORY_CHOICES,default="DIGER"); kullanim_asamasi=models.CharField(max_length=12,choices=USAGE_STAGE_CHOICES,default="KESIM"); birim=models.CharField(max_length=10,choices=UNIT_CHOICES,default="M"); stok_miktari=models.DecimalField(max_digits=14,decimal_places=3,default=0); kritik_stok=models.DecimalField(max_digits=14,decimal_places=3,default=0); tedarikci=models.CharField(max_length=160,blank=True,default=""); aciklama=models.TextField(blank=True,default=""); birim_maliyet=models.DecimalField(max_digits=14,decimal_places=4,default=0); birim_maliyet_para_birimi=models.CharField(max_length=3,choices=CURRENCY_CHOICES,default="TRY"); son_alis_tarihi=models.DateField(null=True,blank=True); image_url=models.URLField(blank=True,default=""); aktif=models.BooleanField(default=True); created_at=models.DateTimeField(auto_now_add=True); updated_at=models.DateTimeField(auto_now=True)
    @property
    def birim_maliyet_tl(self):return to_try(self.birim_maliyet,self.birim_maliyet_para_birimi)
    @property
    def kritik_mi(self):return self.kritik_stok>0 and self.stok_miktari<=self.kritik_stok
    def sync_total_stock(self):
        total=self.warehouse_stocks.aggregate(total=models.Sum("miktar"))["total"] or Decimal("0")
        if self.stok_miktari!=total:
            self.stok_miktari=total; self.save(update_fields=["stok_miktari","updated_at"])
        return total
    def __str__(self):return f"{self.kod} - {self.ad}"

class MaterialWarehouseStock(models.Model):
    material=models.ForeignKey(Material,on_delete=models.CASCADE,related_name="warehouse_stocks")
    warehouse=models.ForeignKey(Warehouse,on_delete=models.PROTECT,related_name="material_stocks")
    renk=models.CharField(max_length=100,blank=True,default="")
    miktar=models.DecimalField(max_digits=14,decimal_places=3,default=0)
    updated_at=models.DateTimeField(auto_now=True)
    class Meta:
        constraints=[models.UniqueConstraint(fields=["material","warehouse","renk"],name="unique_material_warehouse_color")]
        ordering=["material__ad","warehouse__ad","renk"]
    def __str__(self): return f"{self.material.kod} / {self.warehouse.ad}: {self.miktar}"

class MaterialStockMovement(models.Model):
    MOVEMENT_CHOICES=[("GIRIS","Stok Girişi"),("CIKIS","Stok Çıkışı"),("IADE","İade Girişi"),("FIRE","Fire / Zayi"),("DUZELTME_ARTI","Sayım Düzeltmesi +"),("DUZELTME_EKSI","Sayım Düzeltmesi -"),("BASLANGIC","Başlangıç Stoğu"),("URETIM","Üretim Tüketimi"),("URETIM_IADE","Üretim İadesi"),("DANTEL_AYIR","Siparişe Dantel Ayrıldı"),("DANTEL_IADE","Dantel İadesi"),("TRANSFER_CIKIS","Depolar Arası Transfer Çıkışı"),("TRANSFER_GIRIS","Depolar Arası Transfer Girişi")]
    material=models.ForeignKey(Material,on_delete=models.PROTECT,related_name="stock_movements"); warehouse=models.ForeignKey(Warehouse,on_delete=models.PROTECT,null=True,blank=True,related_name="stock_movements"); movement_type=models.CharField(max_length=20,choices=MOVEMENT_CHOICES); miktar=models.DecimalField(max_digits=14,decimal_places=3); onceki_stok=models.DecimalField(max_digits=14,decimal_places=3); sonraki_stok=models.DecimalField(max_digits=14,decimal_places=3); aciklama=models.CharField(max_length=255,blank=True,default=""); islem_yapan=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,blank=True,related_name="material_stock_movements"); order=models.ForeignKey(Order,on_delete=models.SET_NULL,null=True,blank=True,related_name="material_stock_movements"); source_event=models.ForeignKey(OrderEvent,on_delete=models.SET_NULL,null=True,blank=True,related_name="material_stock_movements"); reversed=models.BooleanField(default=False); created_at=models.DateTimeField(auto_now_add=True)
    renk=models.CharField(max_length=100,blank=True,default="")
    class Meta:ordering=["-created_at","-id"]
    @property
    def signed_amount(self):return -self.miktar if self.movement_type in {"CIKIS","FIRE","DUZELTME_EKSI","URETIM","TRANSFER_CIKIS","DANTEL_AYIR"} else self.miktar

class ProductMaterial(models.Model):
    STAGE_CHOICES=Material.USAGE_STAGE_CHOICES
    product_card=models.ForeignKey(ProductCard,on_delete=models.CASCADE,related_name="materials"); material=models.ForeignKey(Material,on_delete=models.PROTECT,related_name="product_usages"); miktar=models.DecimalField(max_digits=12,decimal_places=3); kullanim_asamasi=models.CharField(max_length=12,choices=STAGE_CHOICES,default="KESIM"); notlar=models.CharField(max_length=255,blank=True,default="")
    class Meta:constraints=[models.UniqueConstraint(fields=["product_card","material"],name="unique_product_material")];ordering=["material__ad"]
    @property
    def satir_maliyeti(self):return self.miktar*self.material.birim_maliyet_tl

def _stock_stage_for_event(instance):
    if instance.event_type!="stage" or instance.value!="bitti":return None
    if instance.stage=="kesim_durum":return "KESIM"
    if instance.stage=="susleme_durum":return "SUSLEME"
    return None

def _consume_from_warehouses(material, qty):
    remaining=qty; allocations=[]
    stocks=list(MaterialWarehouseStock.objects.select_for_update().select_related("warehouse").filter(material=material,warehouse__aktif=True,miktar__gt=0).order_by(models.Case(models.When(warehouse__kod="MERKEZ",then=0),default=1),"warehouse__ad","id"))
    if sum((s.miktar for s in stocks),Decimal("0"))<qty:return None
    for stock in stocks:
        if remaining<=0:break
        used=min(stock.miktar,remaining); before=stock.miktar; stock.miktar=before-used; stock.save(update_fields=["miktar","updated_at"]); allocations.append((stock.warehouse,stock.renk,before,stock.miktar,used)); remaining-=used
    material.sync_total_stock(); return allocations

@receiver(post_save,sender=OrderEvent)
def consume_materials_on_stage_completion(sender,instance,created,**kwargs):
    stage=_stock_stage_for_event(instance)
    if not created or not stage:return
    if MaterialStockMovement.objects.filter(order=instance.order,source_event__stage=instance.stage,movement_type="URETIM",reversed=False).exists():return
    try:card=ProductCard.objects.get(urun__kod__iexact=instance.order.urun_kodu)
    except ProductCard.DoesNotExist:return
    usages=list(card.materials.select_related("material").filter(material__kullanim_asamasi=stage))
    if not usages:return
    multiplier=Decimal(instance.order.adet or 1)
    with transaction.atomic():
        plan=[]
        for usage in usages:
            material=Material.objects.select_for_update().get(pk=usage.material_id);qty=(usage.miktar*multiplier).quantize(Decimal("0.001"))
            # Dantel seçimi manuel yapılmışsa bu siparişin dantelleri yalnız seçilen gerçek stoklardan düşer.
            # Başka model danteli kullanıldığında reçetedeki varsayılan dantel ikinci kez düşmemelidir.
            if material.kategori == "DANTEL" and MaterialStockMovement.objects.filter(
                order=instance.order,movement_type="DANTEL_AYIR",reversed=False
            ).exists():
                continue
            if qty<=0:continue
            allocations=_consume_from_warehouses(material,qty)
            if allocations is None: transaction.set_rollback(True); return
            plan.append((material,allocations))
        stage_label="kesim" if stage=="KESIM" else "süsleme"
        for material,allocations in plan:
            for warehouse,renk,before,after,used in allocations:
                MaterialStockMovement.objects.create(material=material,warehouse=warehouse,renk=renk,movement_type="URETIM",miktar=used,onceki_stok=before,sonraki_stok=after,aciklama=f"{instance.order.siparis_numarasi} {stage_label} reçetesi tüketimi",order=instance.order,source_event=instance)

@receiver(pre_delete,sender=OrderEvent)
def restore_materials_when_stage_deleted(sender,instance,**kwargs):
    stage=_stock_stage_for_event(instance)
    lace=instance.event_type=="stage" and instance.stage=="malzeme_durum" and instance.value=="dantel_ayrildi"
    if not stage and not lace:return
    movement_type="DANTEL_AYIR" if lace else "URETIM"
    movements=list(MaterialStockMovement.objects.filter(source_event=instance,movement_type=movement_type,reversed=False).select_related("material","warehouse").order_by("material_id","id"))
    if not movements:return
    with transaction.atomic():
        stage_label="Dantel Ayrıldı" if lace else ("Kesildi" if stage=="KESIM" else "Süsleme Bitti")
        touched=set()
        for movement in movements:
            if not movement.warehouse:continue
            Material.objects.select_for_update().get(pk=movement.material_id)
            stock,_=MaterialWarehouseStock.objects.select_for_update().get_or_create(material=movement.material,warehouse=movement.warehouse,renk=movement.renk,defaults={"miktar":0}); before=stock.miktar; stock.miktar=before+movement.miktar; stock.save(update_fields=["miktar","updated_at"]); MaterialStockMovement.objects.create(material=movement.material,warehouse=movement.warehouse,renk=movement.renk,movement_type="DANTEL_IADE" if lace else "URETIM_IADE",miktar=movement.miktar,onceki_stok=before,sonraki_stok=stock.miktar,aciklama=f"{instance.order.siparis_numarasi} {stage_label} kaydı silindi; stok iade edildi",order=instance.order); movement.reversed=True; movement.save(update_fields=["reversed"]); touched.add(movement.material_id)
        for material_id in touched: Material.objects.get(pk=material_id).sync_total_stock()


class ShowroomDraft(models.Model):
    STATUS_CHOICES=[("DRAFT","Taslak"),("PENDING","Onay Bekliyor"),("APPROVED","Onaylandı"),("TRANSFERRED","Siparişe Aktarıldı")]
    CURRENCY_CHOICES=[("TRY","TL"),("USD","USD"),("EUR","EUR"),("GBP","GBP")]
    DISCOUNT_SCOPE_CHOICES=[("ALL","Tüm ürünler"),("SELECTED","Seçili ürünler")]
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="showroom_drafts")
    customer=models.ForeignKey("core.Musteri",on_delete=models.SET_NULL,null=True,blank=True,related_name="showroom_drafts")
    order_taken_by=models.CharField(max_length=120,blank=True,default="")
    delivery_date=models.DateField(null=True,blank=True)
    invoice_shipment_release_on = models.DateField(null=True, blank=True)
    order_type=models.CharField(max_length=20,choices=Order.SIPARIS_TIPLERI,default="SERI")
    status=models.CharField(max_length=12,choices=STATUS_CHOICES,default="DRAFT")
    currency=models.CharField(max_length=3,choices=CURRENCY_CHOICES,default="TRY")
    profit_rate=models.DecimalField(max_digits=7,decimal_places=2,default=0)
    discount_rate=models.DecimalField(max_digits=7,decimal_places=2,default=0)
    monthly_term_rate=models.DecimalField(max_digits=7,decimal_places=2,default=0)
    usd_try=models.DecimalField(max_digits=12,decimal_places=6,default=1)
    eur_try=models.DecimalField(max_digits=12,decimal_places=6,default=1)
    gbp_try=models.DecimalField(max_digits=12,decimal_places=6,default=1)
    overall_discount_amount=models.DecimalField(max_digits=16,decimal_places=2,default=0)
    vat_rate=models.DecimalField(max_digits=7,decimal_places=2,default=0)
    previous_balance=models.DecimalField(max_digits=16,decimal_places=2,default=0)
    pricing_operations=models.JSONField(default=list,blank=True)
    import_pending_items=models.JSONField(default=list,blank=True)  # Unverified OCR rows, retained without losing missing fields.
    folio_adjustment_target=models.DecimalField(max_digits=16,decimal_places=2,null=True,blank=True)
    discount_scope=models.CharField(max_length=10,choices=DISCOUNT_SCOPE_CHOICES,default="ALL")
    orders_created=models.BooleanField(default=False)
    created_at=models.DateTimeField(auto_now_add=True)
    updated_at=models.DateTimeField(auto_now=True)
    class Meta: ordering=["-updated_at","-id"]
    def __str__(self): return f"Showroom Föyü #{self.pk or 'Yeni'}"


class ShowroomDraftItem(models.Model):
    draft=models.ForeignKey(ShowroomDraft,on_delete=models.CASCADE,related_name="items")
    product_card=models.ForeignKey(ProductCard,on_delete=models.PROTECT,related_name="showroom_draft_items")
    color=models.CharField(max_length=120,blank=True,default="")
    size=models.CharField(max_length=120,blank=True,default="")
    description=models.CharField(max_length=500,blank=True,default="")
    quantity=models.PositiveIntegerField(default=1)
    unit_price=models.DecimalField(max_digits=16,decimal_places=2)
    discount_selected=models.BooleanField(default=True)
    created_at=models.DateTimeField(auto_now_add=True)
    updated_at=models.DateTimeField(auto_now=True)
    class Meta: ordering=["created_at","id"]
    def __str__(self): return f"{self.product_card.urun.kod} x {self.quantity}"


class ShowroomOrderLink(models.Model):
    """Föyden oluşturulan gerçek siparişi kaynağına bağlar."""
    draft=models.ForeignKey(ShowroomDraft,on_delete=models.CASCADE,related_name="order_links")
    draft_item=models.ForeignKey(ShowroomDraftItem,on_delete=models.SET_NULL,null=True,blank=True,related_name="order_links")
    order=models.OneToOneField(Order,on_delete=models.SET_NULL,null=True,blank=True,related_name="showroom_link")
    order_number=models.CharField(max_length=20,blank=True,default="")
    created_at=models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering=["id"]

    def __str__(self):
        return f"Föy #{self.draft_id} -> {self.order_number or (self.order.siparis_numarasi if self.order else 'Silindi')}"


# Invoice models registered with Django through the product_cards app.
from .invoice_models import InvoiceDraft, InvoiceLine, InvoiceManualLine, BizimHesapCustomerMapping, BizimHesapInvoiceTransfer, ParasutInvoiceTransfer, ParasutCustomerMapping, ParasutProductMapping, ParasutOAuthCredential

# Smart pattern master model registered with Django.
from .smart_pattern_models import SmartPatternMaster


class ShowroomFolioPhoto(models.Model):
    draft = models.ForeignKey(ShowroomDraft, on_delete=models.CASCADE, related_name="source_photos")
    storage_path = models.CharField(max_length=500, unique=True)
    original_name = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]


class ManualListPrice(models.Model):
    """Independent list prices; never used for order or cost calculations."""

    product = models.OneToOneField(UrunKod, on_delete=models.CASCADE, related_name="manual_list_price")
    try_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    usd_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    eur_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
