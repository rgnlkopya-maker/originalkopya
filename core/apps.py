from django.apps import AppConfig

class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"

    def ready(self):
        import core.customer_models  # Müşteri iletişim ve adres detayları
        import core.reminder_models  # Hatırlatma modellerini kaydet
        import core.signals       # admin ensure (post_migrate)
        import core.gallery_signals  # Automatically create albums for new products
        import core.signals_qr    # ✅ QR üretimi (post_save)
        import core.manager_notification_signals  # Yönetici operasyon bildirimleri
        from core.business_history import connect_history_signals
        connect_history_signals()
