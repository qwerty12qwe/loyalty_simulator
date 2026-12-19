from decimal import Decimal
from app import create_app, calc
import pytest

@pytest.fixture
def app(tmp_path):
    return create_app({'TESTING':True,'SECRET_KEY':'test-secret','DATABASE':str(tmp_path/'test.sqlite3')})

@pytest.fixture
def client(app): return app.test_client()

def post(client, path, data):
    client.get('/')
    with client.session_transaction() as s:
        token = s['csrf']
    return client.post(path, data={**data, 'csrf': token}, follow_redirects=True)

def setup_base(client):
    post(client,'/rules',{'name':'Контрольный','bonus_percent':'5','cap_percent':'20','cost_percent':'60','growth_percent':'0'})
    post(client,'/customers',{'name':'Тестовый покупатель','opening_balance':'200'})

def test_acceptance_calculation():
    r=calc('1000','200','200','5','20','60')
    assert r['used']==Decimal('200.00')
    assert r['earned']==Decimal('40.00')
    assert r['balance']==Decimal('40.00')
    assert r['contribution']==Decimal('200.00')

def test_current_purchase_earnings_not_spendable(client):
    setup_base(client)
    post(client,'/customers/1/delete',{}) if False else None
    # Add a second customer with zero opening balance and a requested redemption.
    post(client,'/customers',{'name':'Нулевой баланс','opening_balance':'0'})
    response=post(client,'/purchases',{'purchased_on':'2026-12-01','customer_id':'2','scenario_id':'1','amount':'1000','requested_bonus':'200'})
    assert 'списано 0,00 ₽, начислено 50,00 ₽' in response.get_data(as_text=True)
    with client.application.db() as c:
        row=c.execute('SELECT used_bonus,earned_bonus,balance_after FROM purchases').fetchone()
    assert row['used_bonus']=='0.00' and row['earned_bonus']=='50.00' and row['balance_after']=='50.00'

def test_invalid_purchase_does_not_change_data(client):
    setup_base(client)
    response=post(client,'/purchases',{'purchased_on':'2026-12-01','customer_id':'1','scenario_id':'1','amount':'-10','requested_bonus':'100'})
    assert 'больше нуля' in response.get_data(as_text=True)
    with client.application.db() as c: assert c.execute('SELECT COUNT(*) FROM purchases').fetchone()[0]==0

def test_persistence_and_sequential_balance(client):
    setup_base(client)
    post(client,'/purchases',{'purchased_on':'2026-12-01','customer_id':'1','scenario_id':'1','amount':'1000','requested_bonus':'200'})
    with client.application.db() as c:
        row=c.execute('SELECT * FROM purchases').fetchone()
        assert row['used_bonus']=='200.00' and row['earned_bonus']=='40.00' and row['balance_after']=='40.00'
    # Second purchase can now use the 40 bonuses earned by the first purchase.
    post(client,'/purchases',{'purchased_on':'2026-12-02','customer_id':'1','scenario_id':'1','amount':'1000','requested_bonus':'100'})
    with client.application.db() as c:
        rows=c.execute('SELECT used_bonus,balance_after FROM purchases ORDER BY id').fetchall()
    assert rows[1]['used_bonus']=='40.00'

def test_chronological_conflict_rejected(client):
    setup_base(client)
    post(client,'/purchases',{'purchased_on':'2026-12-02','customer_id':'1','scenario_id':'1','amount':'1000','requested_bonus':'0'})
    response=post(client,'/purchases',{'purchased_on':'2026-12-01','customer_id':'1','scenario_id':'1','amount':'1000','requested_bonus':'0'})
    assert 'хронологическом порядке' in response.get_data(as_text=True)
    with client.application.db() as c: assert c.execute('SELECT COUNT(*) FROM purchases').fetchone()[0]==1

def test_seed_is_idempotent(tmp_path):
    app=create_app({'TESTING':True,'SECRET_KEY':'x','DATABASE':str(tmp_path/'seed.sqlite3')})
    runner=app.test_cli_runner(); runner.invoke(args=['seed-demo']); runner.invoke(args=['seed-demo'])
    with app.db() as c:
        assert c.execute('SELECT COUNT(*) FROM customers').fetchone()[0]==5
        assert c.execute('SELECT COUNT(*) FROM purchases').fetchone()[0]==20
        assert c.execute('SELECT COUNT(*) FROM scenarios').fetchone()[0]==2

def test_routes_and_csrf(client):
    for path in ['/','/rules','/customers','/purchases','/comparison']:
        assert client.get(path).status_code==200
    assert client.post('/rules',data={'name':'x'}).status_code==400
