from core.instrument_cari_corrections import instrument_cari_correction
from core.gallery_links import gallery_links, gallery_link_save, gallery_cover_image, gallery_group_cover_image, gallery_group_save, gallery_customer_add, gallery_note_add, gallery_note_delete
from django.contrib import admin
from django.urls import include, path
from django.conf import settings
from django.conf.urls.static import static
from django.contrib.auth import logout
from django.shortcuts import redirect
from core import views
from core.gallery_google_photos import photos_picker_start, photos_picker_callback, photos_picker_wait, photos_picker_status
from core.product_gallery_views import gallery_new_product, product_gallery, create_album, create_group as gallery_create_group_view, upload_media, media_view, cover_media, reorder_media, delete_media
from core.notification_center_views import notification_center
from core.notification_inbox import notification_list as manager_notification_list, notification_unread_status, notification_delete, notification_delete_all
from product_cards.folio_receipts import folio_receipt
from core.instrument_views import instrument_list, instrument_edit, instrument_detail, instrument_endorser_add, instrument_mapping_save, instrument_inline_add, instrument_inline_status_update, instrument_bookkeeping_mark
from core.instrument_attachment_views import attachment_upload, attachment_view, attachment_delete
from core.instrument_backup_views import instrument_backup
from core.instrument_views import instrument_list as instrument_password_gate_view
from core.privacy_policy_views import privacy_policy
from core.backup_center_views import backup_center, backup_policy_update
from core import document_archive_views, shipping_box_views
from core.cash_views import cash_page
from core.cash_transfer_views import cash_transfer
from core.bank_statement_views import bank_statement
from core.financial_position_views import financial_position
from core.retail_preview import retail_preview
from core.retail_collection_views import retail_collection_detail
from core.backup_scheduler_views import scheduler_tick
from core.instrument_drive_oauth import connect as instrument_drive_connect, callback as instrument_drive_callback, disconnect as instrument_drive_disconnect
from core.print_tracking_views import mark_order_print, reset_order_print
from core.order_video_views import order_video_upload, order_video_delete
from core.consignment_views import consignment_list, consignment_add, consignment_use, consignment_send_order, consignment_return_order
from core.order_transfer_views import transfer_production_history, search_transfer_targets, order_by_number
from core.price_history_views import customer_product_price_history
from core.multi_order_views import order_multi_create
from core.persistent_order_image_views import order_edit_persistent, order_detail_persistent, delete_order_image_by_url
from core.catalog_reactivation_views import musteri_ekle_veya_aktif_et, renk_ekle_veya_aktif_et, beden_ekle_veya_aktif_et, urun_kod_ekle_veya_aktif_et
from core.views import health_check
from core.order_notice_views import order_notice
from core.order_flag_views import create_order_flag, close_order_flag
from core.system_health_views import system_health
from core.order_list_enhanced import order_list as enhanced_order_list
from core.production_stage_control_views import production_stage_control, exclude_from_production_stage_control, restore_to_production_stage_control
from core.workshop_live_views import workshop_live, workshop_live_hide, workshop_live_version
from core.fair_model_labels_views import fair_model_labels
from core.assistant_views import assistant_page, assistant_api, assistant_clear, assistant_thread_action
from core.team_views import employee_detail, user_management_view, preview_user, preview_user_exit
from core.audit_views import employee_audit_logs
from core.business_history_views import business_history
from core.fason_views import fasoncu_raporu, fasoncu_detay
from core.nakis_views import nakisci_raporu, nakisci_detay
from core.depo_views import depo_ozet as managed_depo_ozet
from core.customer_report_views import customer_comparison_report, customer_detail_report, customer_consignment_partial
from core.product_report_views import product_performance_report
from core.customer_views import cari_hub, customer_list, customer_edit
from core.customer_account_views import customer_account
from core.party_payment_views import party_cash_undo
from core.shipment_overview_views import shipment_overview
from core.siparis_finans_report_views import siparis_finans_raporu, siparis_finans_foyleri, siparis_finans_foy_detay
from core.reminder_views import reminder_management, reminder_complete, reminder_toggle, reminder_pending_api, my_reminders, reminder_tick
from core.todo_views import todo_list, todo_complete, todo_snooze, todo_delete, todo_pending_alarms
from core.message_views import messages_home, start_direct, create_group, send_message, thread_messages, unread_count, group_manage, message_action, forward_message, create_poll, vote_poll, search_messages, starred_messages, share_contact
from core.push_views import push_config, push_subscribe, push_unsubscribe, service_worker, push_test_once
from core.patron_dashboard_views import patron_dashboard, patron_staff_summary

def logout_view(request):
    logout(request)
    return redirect('/login/')

from core.cad_lab_views import cad_lab
from core.showroom_views import showroom, showroom_v2

urlpatterns = [
    path("yonetim/degisiklik-gecmisi/", business_history, name="business_history"),
    path("attendance/maaslar/degisiklik-gecmisi/", business_history, {"payroll": True}, name="business_history_payroll"),
    path("urun-albumu/", gallery_links, name="product_gallery"),
    path("urun-albumu/<int:album_id>/kapak/", gallery_cover_image, name="gallery_cover_image"),
    path("urun-albumu/grup/<int:group_id>/kapak/", gallery_group_cover_image, name="gallery_group_cover_image"),
    path("urun-albumu/grup/<int:group_id>/baglanti/", gallery_group_save, name="gallery_group_save"),
    path("urun-albumu/<int:album_id>/musteri-ekle/", gallery_customer_add, name="gallery_customer_add"),
    path("urun-albumu/grup/<int:group_id>/not-ekle/", gallery_note_add, name="gallery_note_add"),
    path("urun-albumu/not/<int:note_id>/sil/", gallery_note_delete, name="gallery_note_delete"),
    path("urun-albumu/<int:album_id>/baglanti/", gallery_link_save, name="gallery_link_save"),
    path("urun-albumu/google-photos/secim/", photos_picker_wait, name="gallery_photos_picker_wait"),
    path("urun-albumu/google-photos/durum/", photos_picker_status, name="gallery_photos_picker_status"),
    path("urun-albumu/google-photos/callback/", photos_picker_callback, name="gallery_photos_picker_callback"),
    path("urun-albumu/grup/<int:group_id>/google-photos/", photos_picker_start, name="gallery_photos_picker_start"),
    path("urun-albumu/yeni-urun/", gallery_new_product, name="gallery_new_product"),
    path("urun-albumu/yeni/", create_album, name="gallery_create_album"),
    path("urun-albumu/<int:album_id>/grup/", gallery_create_group_view, name="gallery_create_group"),
    path("urun-albumu/medya/<int:media_id>/", media_view, name="gallery_media_view"),
    path("internal/backup-scheduler/tick/", scheduler_tick, name="backup_scheduler_tick"),
    path("yonetim/yedekleme-merkezi/", backup_center, name="backup_center"),
    path("yonetim/evrak-arsivi/", document_archive_views.archive_index, name="document_archive"),
    path("attendance/maaslar/kasa/", cash_page, name="cash_page"),
    path("attendance/maaslar/kasa/virman/", cash_transfer, name="cash_transfer"),
    path("attendance/maaslar/kasa/banka/", bank_statement, name="bank_statement"),
    path("attendance/maaslar/kasa/finans-durumu/", financial_position, name="financial_position"),
    path("cari/kasa/<int:pk>/geri-al/", party_cash_undo, name="party_cash_undo"),
    path("perakende/", retail_preview, name="retail_preview"),
    path("perakende/<int:pk>/tahsilat/", retail_collection_detail, name="retail_collection_detail"),
    path("yonetim/evrak-arsivi/klasor/yeni/", document_archive_views.archive_create_folder, name="document_archive_create_folder"),
    path("yonetim/evrak-arsivi/yukle/", document_archive_views.archive_upload, name="document_archive_upload"),
    path("yonetim/evrak-arsivi/klasor/<uuid:folder_id>/", document_archive_views.archive_index, name="document_archive_folder"),
    path("yonetim/evrak-arsivi/klasor/<uuid:folder_id>/yeni/", document_archive_views.archive_create_folder, name="document_archive_child"),
    path("yonetim/evrak-arsivi/klasor/<uuid:folder_id>/yukle/", document_archive_views.archive_upload, name="document_archive_folder_upload"),
    path("yonetim/evrak-arsivi/evrak/<uuid:document_id>/", document_archive_views.archive_file, name="document_archive_file"),
    path("yonetim/yedekleme-merkezi/ayar/", backup_policy_update, name="backup_policy_update"),
    path("gizlilik-politikasi/", privacy_policy, name="privacy_policy"),
    path("muhasebe/cek-senet/foy/<int:draft_id>/tahsilat/", folio_receipt, {"instrument":True}, name="folio_instrument_receipt"),
    path("muhasebe/cek-senet/", instrument_list, name="instrument_list"),
    path("muhasebe/cek-senet/sifre/", instrument_password_gate_view, name="instrument_password_gate"),
    path("muhasebe/cek-senet/yedekle/", instrument_backup, name="instrument_backup"),
    path("muhasebe/cek-senet/google/baglan/", instrument_drive_connect, name="instrument_drive_connect"),
    path("muhasebe/cek-senet/google/callback/", instrument_drive_callback, name="instrument_drive_callback"),
    path("muhasebe/cek-senet/google/baglantiyi-kes/", instrument_drive_disconnect, name="instrument_drive_disconnect"),
    path("muhasebe/cek-senet/<int:pk>/bizimhesap-isaret/", instrument_bookkeeping_mark, name="instrument_bookkeeping_mark"),
    path("muhasebe/cek-senet/<int:pk>/hareket-kaydet/", instrument_inline_status_update, name="instrument_inline_status_update"),
    path("muhasebe/cek-senet/satir-kaydet/", instrument_inline_add, name="instrument_inline_add"),
    path("muhasebe/cek-senet/yeni/", instrument_edit, name="instrument_new"),
    path("muhasebe/cek-senet/<int:pk>/fotograflar/yukle/", attachment_upload, name="instrument_attachment_upload"),
    path("muhasebe/cek-senet/<int:pk>/fotograflar/<int:attachment_id>/", attachment_view, name="instrument_attachment_view"),
    path("muhasebe/cek-senet/<int:pk>/fotograflar/<int:attachment_id>/sil/", attachment_delete, name="instrument_attachment_delete"),
    path("muhasebe/cek-senet/<int:pk>/", instrument_detail, name="instrument_detail"),
    path("muhasebe/cek-senet/<int:pk>/duzenle/", instrument_edit, name="instrument_edit"),
    path("muhasebe/cek-senet/<int:pk>/cari-duzeltme/", instrument_cari_correction, name="instrument_cari_correction"),
    path("muhasebe/cek-senet/<int:pk>/ciranta-ekle/", instrument_endorser_add, name="instrument_endorser_add"),
    path("muhasebe/cek-senet/<int:pk>/cari-eslestir/", instrument_mapping_save, name="instrument_mapping_save"),
    path("kalip-cad/", cad_lab, name="cad_lab"),
    path("3d-showroom/", showroom, name="moli_3d_showroom"),
    path("3d-showroom-v2/", showroom_v2, name="moli_3d_showroom_v2"),
    path("patron/", patron_dashboard, name="patron_dashboard"),
    path("patron/personel-ozeti/", patron_staff_summary, name="patron_staff_summary"),
    path("orders/<int:order_id>/bayrak/ekle/", create_order_flag, name="create_order_flag"),
    path("bayrak/<int:flag_id>/kapat/", close_order_flag, name="close_order_flag"),
    path("orders/<int:order_id>/uyari/", order_notice, name="order_notice"),
    path("sw.js", service_worker, name="service_worker"), path("push/config/", push_config, name="push_config"), path("push/subscribe/", push_subscribe, name="push_subscribe"), path("push/unsubscribe/", push_unsubscribe, name="push_unsubscribe"), path("push-test-9f3a71/", push_test_once),
    path("yonetim/yurtdisi-musteriler/", include("sales_prospects.urls")),
    path("yonetim/bildirim-merkezi/", notification_center, name="notification_center"),
    path("notifications/", manager_notification_list, name="notification_list"), path("notifications/unread-status/", notification_unread_status, name="notification_unread_status"), path("notifications/sil/tumu/", notification_delete_all, name="notification_delete_all"), path("notifications/sil/<int:notification_id>/", notification_delete, name="notification_delete"), path("admin/", admin.site.urls), path("login/", views.custom_login, name="login"), path("login/location-verify/", views.staff_login_location_verify, name="staff_login_location_verify"), path("mesai-sonrasi-konum/", views.staff_after_hours_location_gate, name="staff_after_hours_location_gate"), path("mesai-sonrasi-konum/dogrula/", views.staff_after_hours_location_verify, name="staff_after_hours_location_verify"), path("custom-login/", views.custom_login, name="custom_login"), path("logout/", logout_view, name="logout"),
    path("mesajlar/", messages_home, name="messages_home"), path("mesajlar/<int:thread_id>/", messages_home, name="messages_thread"), path("mesajlar/yeni/birebir/", start_direct, name="messages_start_direct"), path("mesajlar/yeni/grup/", create_group, name="messages_create_group"), path("mesajlar/<int:thread_id>/gonder/", send_message, name="messages_send"), path("mesajlar/<int:thread_id>/api/", thread_messages, name="messages_thread_api"), path("mesajlar/<int:thread_id>/grup-yonet/", group_manage, name="messages_group_manage"), path("mesajlar/<int:thread_id>/anket/", create_poll, name="messages_create_poll"), path("mesajlar/<int:thread_id>/ara/", search_messages, name="messages_search"), path("mesajlar/<int:thread_id>/kisi-paylas/", share_contact, name="messages_share_contact"), path("mesajlar/mesaj/<int:message_id>/islem/", message_action, name="messages_message_action"), path("mesajlar/mesaj/<int:message_id>/ilet/", forward_message, name="messages_forward"), path("mesajlar/anket/<int:option_id>/oy/", vote_poll, name="messages_poll_vote"), path("mesajlar-api/yildizlilar/", starred_messages, name="messages_starred"), path("mesajlar-api/okunmamis/", unread_count, name="messages_unread_count"), path("hatirlatmalar/", reminder_management, name="reminder_management"), path("hatirlatmalarim/", my_reminders, name="my_reminders"), path("hatirlatmalar-api/bekleyen/", reminder_pending_api, name="reminder_pending_api"), path("hatirlatmalar/<int:reminder_id>/tamamla/", reminder_complete, name="reminder_complete"), path("hatirlatmalar/<int:reminder_id>/durum/", reminder_toggle, name="reminder_toggle"), path("internal/reminders/tick/", reminder_tick, name="reminder_tick"), path("yapilacaklar/", todo_list, name="todo_list"), path("yapilacaklar/api/alarmlar/", todo_pending_alarms, name="todo_pending_alarms"), path("yapilacaklar/<int:todo_id>/tamamla/", todo_complete, name="todo_complete"), path("yapilacaklar/<int:todo_id>/ertele/", todo_snooze, name="todo_snooze"), path("yapilacaklar/<int:todo_id>/sil/", todo_delete, name="todo_delete"),
    path("tedarikciler/", include("suppliers.urls")),
    path("attendance/", include("attendance.urls")), path("planlama/", include("planning.urls")), path("urun-kartlari/", include("product_cards.urls")), path("stok/", include("inventory.urls")), path("kalite/", include("quality_tracking.urls")), path("ayarlar/", include("app_settings.urls")),
    path("konsinye/", consignment_list, name="consignment_list"), path("konsinye/ekle/", consignment_add, name="consignment_add"), path("order/<int:order_id>/konsinye-karsila/", consignment_use, name="consignment_use"), path("order/<int:order_id>/konsinyeye-gonder/", consignment_send_order, name="consignment_send_order"), path("order/<int:order_id>/konsinyeden-geri-geldi/", consignment_return_order, name="consignment_return_order"),
    path("order/<int:pk>/mark-print/", mark_order_print, name="mark_order_print"),
    path("order/<int:pk>/reset-print/", reset_order_print, name="reset_order_print"),
    path("order/<int:pk>/video/add/", order_video_upload, name="order_video_upload"),
    path("order/<int:pk>/video/<int:video_id>/delete/", order_video_delete, name="order_video_delete"),
    path("orders/malzeme-eksik/", enhanced_order_list, {"missing_material_only": True}, name="missing_material_orders"),
    path("orders/malzeme-eksik/excel/", views.order_excel_export, {"missing_material_only": True}, name="missing_material_orders_excel"),
    path("", enhanced_order_list, name="order_list"), path("uretim-asama-kontrolu/", production_stage_control, name="production_stage_control"), path("atolye-canli-durum/", workshop_live, name="workshop_live"), path("fuar-model-etiketleri/", fair_model_labels, name="fair_model_labels"), path("atolye-canli-durum/version/", workshop_live_version, name="workshop_live_version"), path("atolye-canli-durum/<int:event_id>/kaldir/", workshop_live_hide, name="workshop_live_hide"), path("uretim-asama-kontrolu/<int:order_id>/listeden-cikar/", exclude_from_production_stage_control, name="exclude_from_production_stage_control"), path("uretim-asama-kontrolu/cikarilan/<int:exclusion_id>/geri-al/", restore_to_production_stage_control, name="restore_to_production_stage_control"), path("order/new/", views.order_create, name="order_create"), path("order/<int:pk>/", order_detail_persistent, name="order_detail"), path("order/<int:pk>/edit/", order_edit_persistent, name="order_edit"), path("order/<int:pk>/delete-image-by-url/", delete_order_image_by_url, name="delete_order_image_by_url"),
    path("order/<int:source_order_id>/production-transfer/", transfer_production_history, name="transfer_production_history"), path("order/<int:source_order_id>/production-transfer/search/", search_transfer_targets, name="search_transfer_targets"), path("order-no/<str:order_number>/", order_by_number, name="order_by_number"),
    path("orders/<int:pk>/malzeme-eksik/", views.report_missing_material, name="report_missing_material"),
    path("operasyon/koliler/", shipping_box_views.box_list, name="shipping_box_list"),
    path("operasyon/koliler/<int:pk>/", shipping_box_views.box_detail, name="shipping_box_detail"),
    path("operasyon/koliler/<int:pk>/kapat/", shipping_box_views.box_close, name="shipping_box_close"),
    path("operasyon/koliler/<int:pk>/satir/<int:item_pk>/cikar/", shipping_box_views.box_remove_item, name="shipping_box_remove_item"),
    path("order/<int:pk>/koli/", shipping_box_views.box_pick, name="shipping_box_pick"),
    path("orders/<int:pk>/dantel-stok/", views.order_lace_stock_options, name="order_lace_stock_options"), path("orders/<int:pk>/update/", views.update_stage, name="update_stage"), path("order/<int:pk>/delete/", views.order_delete, name="order_delete"), path("orders/<int:pk>/upload-image/", views.order_upload_image, name="order_upload_image"), path("orders/<int:pk>/add-image/", views.order_add_image, name="order_add_image"), path("images/<int:image_id>/delete/", views.delete_order_image, name="delete_order_image"), path("images/<int:image_id>/", views.view_image, name="view_image"), path("orders/multi-create/", order_multi_create, name="order_multi_create"), path("ajax/gecmis-fiyatlar/", customer_product_price_history, name="customer_product_price_history"),
    path("cariler/", cari_hub, name="cari_hub"),
    path("musteriler/", customer_list, name="customer_list"), path("musteriler/<int:customer_id>/cari/", customer_account, name="customer_account"), path("musteriler/<int:customer_id>/duzenle/", customer_edit, name="customer_edit"), path("musteri/new/", views.musteri_create, name="musteri_create"), path("ajax/musteri/ekle/", musteri_ekle_veya_aktif_et, name="ajax_musteri_ekle"), path("ajax/musteri/pasif-yap/", views.musteri_pasif_yap_ajax, name="musteri_pasif_yap_ajax"), path("users/", user_management_view, name="user_management"), path("users/preview/exit/", preview_user_exit, name="preview_user_exit"), path("users/<int:user_id>/preview/", preview_user, name="preview_user"), path("users/<int:user_id>/", employee_detail, name="employee_detail"), path("users/<int:user_id>/islem-kayitlari/", employee_audit_logs, name="employee_audit_logs"),
    path("reports/", views.reports_view, name="reports"), path("staff-reports/", views.staff_reports_view, name="staff_reports"), path("reports/giden-urunler/", views.giden_urunler_raporu, name="giden_urunler_raporu"), path("reports/home/", views.reports_home, name="reports_home"), path("reports/fasoncu/", fasoncu_raporu, name="fasoncu_raporu"), path("reports/fasoncu/<int:fasoncu_id>/", fasoncu_detay, name="fasoncu_detay"), path("reports/nakisci/", nakisci_raporu, name="nakisci_raporu"), path("reports/nakisci/<int:nakisci_id>/", nakisci_detay, name="nakisci_detay"), path("reports/musteri-karsilastirma/", customer_comparison_report, name="customer_comparison_report"), path("reports/urun-performans/", product_performance_report, name="product_performance_report"), path("reports/musteri-karsilastirma/<int:customer_id>/", customer_detail_report, name="customer_detail_report"), path("reports/musteri-karsilastirma/<int:customer_id>/konsinye/", customer_consignment_partial, name="customer_consignment_partial"),
    path("reports/sevkiyat-durumu/", shipment_overview, name="shipment_overview"),
    path("reports/siparis-finans/", siparis_finans_raporu, name="siparis_finans_raporu"), path("reports/siparis-finans/foyler/", siparis_finans_foyleri, name="siparis_finans_foyleri"), path("reports/siparis-finans/foyler/<int:draft_id>/", siparis_finans_foy_detay, name="siparis_finans_foy_detay"),
    path("product-costs/", views.product_cost_list, name="product_cost_list"), path("events/<int:event_id>/delete/", views.delete_order_event, name="delete_order_event"), path("asistan/", assistant_page, name="ai_assistant"), path("api/assistant/", assistant_api, name="ai_assistant_api"), path("api/assistant/clear/", assistant_clear, name="ai_assistant_clear"), path("api/assistant/threads/", assistant_thread_action, name="ai_assistant_threads"), path("bildirim/<int:pk>/", views.notification_read, name="notification_read"), path("bildirim-okundu/<int:pk>/", views.mark_notification_read, name="mark_notification_read"),
    path("fasoncu/yeni/", views.fasoncu_yeni, name="fasoncu_yeni"), path("nakisci/yeni/", views.nakisci_ekle, name="nakisci_yeni"), path("order/<int:order_id>/stok-ekle/", views.stok_ekle, name="stok_ekle"), path("depolar/", managed_depo_ozet, name="depo_ozet"), path("depolar/detay/<str:depo_adi>/", views.depo_detay, name="depo_detay"), path("depolar/arama/", views.depo_arama, name="depo_arama"), path("depolar/hazirdan-ver/<int:stok_id>/", views.hazirdan_ver, name="hazirdan_ver"), path("order/<int:pk>/cikti-alindi/", views.cikti_alindi, name="cikti_alindi"),
    path("ajax/beden/ekle/", beden_ekle_veya_aktif_et, name="beden_ekle_ajax"), path("ajax/beden/pasif-yap/", views.beden_pasif_yap_ajax, name="beden_pasif_yap_ajax"), path("ajax/urun-kod/ekle/", urun_kod_ekle_veya_aktif_et, name="urun_kod_ekle_ajax"), path("ajax/urun-kod/tip-guncelle/", views.urun_kod_tipi_guncelle_ajax, name="urun_kod_tipi_guncelle_ajax"), path("ajax/urun-kod/pasif-yap/", views.urun_kod_pasif_yap_ajax, name="urun_kod_pasif_yap_ajax"), path("ajax/renk/ekle/", renk_ekle_veya_aktif_et, name="renk_ekle_ajax"), path("ajax/renk/pasif-yap/", views.renk_pasif_yap_ajax, name="renk_pasif_yap_ajax"),
    path("orders/print/", views.order_print, name="order_print"), path("orders/label/print/", views.order_label_print, name="order_label_print"), path("orders/lace-label/print/", views.order_label_print, {"lace": True}, name="order_lace_label_print"), path("orders/export/excel/", views.order_excel_export, name="order_excel_export"), path("order/<int:pk>/toggle-active/", views.order_toggle_active, name="order_toggle_active"), path("reports/dashboard/", views.dashboard_view, name="dashboard"), path("reports/shipped-live/", views.live_shipped_orders, name="live_shipped_orders"), path("reports/sevkiyat-finans/", views.sevkiyat_finans_tablosu, name="sevkiyat_finans_tablosu"), path("reports/personel/", views.personel_raporu, name="personel_raporu"), path("health/", health_check), path("sistem-sagligi/", system_health, name="system_health"),
]
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
