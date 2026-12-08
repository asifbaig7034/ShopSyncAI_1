"""A pending privacy request must refresh its scope and be safe to retry."""
from uuid import uuid4
import pytest
from backend.app.application.services import customer_records, storefront_accounts, order_service
from backend.app.application.services.customer_privacy import CustomerDataBusy


def test_erasure_retry_includes_new_order_and_removes_account_without_losing_ledger(demo):
    client, database, _, _ = demo
    created = client.post('/api/account/signup', json={'name': 'Privacy Owner', 'email': 'privacy-owner@example.com', 'business_name': 'Test shop', 'password': 'privacy-password-123'})
    assert created.status_code == 201
    owner = database.owners.find_one({'email': 'privacy-owner@example.com'})
    account = storefront_accounts.register_account(database, owner, 'Test Customer', 'privacy-customer@example.com', 'private-password-123')
    cid = uuid4().hex
    owner_id = str(owner['_id'])
    customer_id = account['customer_id']
    database.conversations.insert_one({'_id': cid, 'owner_id': owner_id, 'customer_id': customer_id, 'channel': 'storefront', 'messages': [], 'mode': 'human'})
    engine = order_service.service_for_owner(owner)
    product = engine.add_product('PRIVACY', 'Test product', 100000, 3)
    def draft():
        order = engine.create_storefront_draft('923001234567', 'Test Customer', [{'product_id': product['id'], 'quantity': 1}], 'Test Street, Lahore', 'COD', uuid4().hex)
        database.storefront_order_prompts.insert_one({'_id': order['id'], 'owner_id': owner_id, 'customer_id': customer_id})
        return order
    first = draft()
    with pytest.raises(CustomerDataBusy): customer_records.erase_all_customer_records(database, owner, cid)
    engine.cancel(first['id'])
    later = draft()
    with pytest.raises(CustomerDataBusy): customer_records.erase_all_customer_records(database, owner, cid)
    engine.cancel(later['id'])
    result = customer_records.erase_all_customer_records(database, owner, cid)
    assert result['redacted_orders'] == 2
    assert database.storefront_customers.count_documents({'customer_id': customer_id}) == 0
    assert engine.get_order(first['id'])['delivery_address'] == 'Removed'
    assert engine.get_order(later['id'])['customer_name'] == 'Removed customer'
    assert engine.product_list()[0]['stock_qty'] == 3
    assert engine.financial_summary()['booked_net_cents'] == 0
    assert customer_records.erase_all_customer_records(database, owner, cid)['erased'] is True
