"""职位永久查重和异常重启后的防重发。"""

from boss_app.core.database import get_db
from boss_app.models.application import add_application, soft_delete_application, update_application_status
from boss_app.models.delivery_history import claim_delivery, confirm_delivery, delivery_block_reason, find_application_by_job_key


def test_old_application_with_different_tracking_url_still_blocks(test_db):
    first = "https://www.zhipin.com/job_detail/abcdef.html?lid=old&securityId=old"
    second = "https://www.zhipin.com/job_detail/abcdef.html?lid=new"
    aid = add_application({"title": "开发", "url": first})
    update_application_status(aid, "applied")
    get_db().execute("UPDATE applications SET greeting_sent_at='2020-01-01', updated_at='2020-01-01' WHERE id=?", (aid,))
    get_db().commit()
    soft_delete_application(aid)
    assert "已投递" in delivery_block_reason(second)
    assert not claim_delivery(second)
    assert not delivery_block_reason("https://www.zhipin.com/job_detail/other.html")


def test_pending_claim_survives_new_service_and_confirm_is_permanent(test_db):
    url = "https://www.zhipin.com/job_detail/xyz.html?lid=1"
    assert claim_delivery(url)
    assert not claim_delivery(url.replace("lid=1", "lid=2"))
    assert "待核查" in delivery_block_reason(url)
    confirm_delivery(url)
    assert "已投递" in delivery_block_reason(url)
    assert not claim_delivery(url)


def test_identity_uses_case_sensitive_id_not_title_or_company(test_db):
    assert claim_delivery("https://www.zhipin.com/job_detail/Abcd.html")
    assert claim_delivery("https://www.zhipin.com/job_detail/abcd.html")
    assert not claim_delivery("https://www.zhipin.com.example.test/job_detail/abcd.html")


def test_active_application_uses_same_record_across_tracking_parameters(test_db):
    aid = add_application({"title": "后端开发", "url": "https://www.zhipin.com/job_detail/record.html?lid=old"})
    assert find_application_by_job_key("https://www.zhipin.com/job_detail/record.html")["id"] == aid
