from flask import Flask, render_template, request, redirect, url_for, flash, session, abort, make_response
import sqlite3, os, secrets, csv, io
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import date
from pathlib import Path

BASE = Path(__file__).resolve().parent

def D(v):
    try:
        x=Decimal(str(v).replace(' ', '').replace(',', '.'))
        if not x.is_finite(): raise ValueError
        return x
    except (InvalidOperation, ValueError): raise ValueError('Введите корректное число.')

def money(v): return D(v).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
def fmt(v): return f"{money(v):,.2f}".replace(',', ' ').replace('.', ',')
def pct(v): return f"{D(v).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):.2f}".replace('.', ',')
def calc(amount, balance, requested, b, c, v):
    amount,balance,requested,b,c,v=map(D,(amount,balance,requested,b,c,v))
    used=min(requested,balance,amount*c/Decimal(100))
    earned=(amount-used)*b/Decimal(100)
    revenue=amount-used
    cost=amount*v/Decimal(100)
    return {'used':money(used),'earned':money(earned),'revenue':money(revenue),'cost':money(cost),'contribution':money(revenue-cost),'balance':money(balance-used+earned)}

def create_app(test_config=None):
    app=Flask(__name__)
    app.config.update(SECRET_KEY=os.environ.get('SECRET_KEY') or secrets.token_hex(32), DATABASE=os.environ.get('DATABASE_PATH', str(BASE/'instance'/'loyalty.sqlite3')))
    if test_config: app.config.update(test_config)
    Path(app.config['DATABASE']).parent.mkdir(parents=True,exist_ok=True)
    def db():
        con=sqlite3.connect(app.config['DATABASE']); con.row_factory=sqlite3.Row; con.execute('PRAGMA foreign_keys=ON'); return con
    @contextmanager
    def connection():
        con=db()
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()
    app.db=db
    def init_db():
        with connection() as c:
            c.executescript('''
            CREATE TABLE IF NOT EXISTS scenarios(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, bonus_percent TEXT NOT NULL, cap_percent TEXT NOT NULL, cost_percent TEXT NOT NULL, growth_percent TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS customers(id INTEGER PRIMARY KEY, name TEXT NOT NULL, opening_balance TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS purchases(id INTEGER PRIMARY KEY, purchased_on TEXT NOT NULL, customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE RESTRICT, amount TEXT NOT NULL, requested_bonus TEXT NOT NULL, scenario_id INTEGER NOT NULL REFERENCES scenarios(id) ON DELETE RESTRICT, used_bonus TEXT NOT NULL, earned_bonus TEXT NOT NULL, revenue TEXT NOT NULL, cost TEXT NOT NULL, contribution TEXT NOT NULL, balance_after TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE INDEX IF NOT EXISTS idx_purchases_customer_date ON purchases(customer_id,purchased_on,id);
            CREATE INDEX IF NOT EXISTS idx_purchases_scenario ON purchases(scenario_id);
            CREATE TABLE IF NOT EXISTS demo_marker(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            ''')
    init_db()
    @app.before_request
    def csrf_check():
        if 'csrf' not in session: session['csrf']=secrets.token_urlsafe(24)
        if request.method=='POST' and request.form.get('csrf') != session.get('csrf'): abort(400, 'Не пройдена проверка безопасности формы. Обновите страницу.')
    @app.context_processor
    def inject(): return {'csrf':session.get('csrf'), 'fmt':fmt, 'pct':pct}
    def val(name, required=True):
        x=request.form.get(name,'').strip()
        if required and not x: raise ValueError('Заполните обязательное поле.')
        return x
    def percent(name, minimum=0):
        x=D(val(name));
        if x < minimum or x > 100 and name!='growth_percent': raise ValueError('Значение должно быть от 0 до 100.')
        return x
    @app.get('/')
    def index():
        with connection() as c:
            scenarios=c.execute('SELECT * FROM scenarios ORDER BY id').fetchall(); customers=c.execute('SELECT * FROM customers ORDER BY id').fetchall(); purchases=c.execute('''SELECT p.*,c.name customer,s.name scenario FROM purchases p JOIN customers c ON c.id=p.customer_id JOIN scenarios s ON s.id=p.scenario_id ORDER BY p.purchased_on DESC,p.id DESC LIMIT 8''').fetchall()
            total=c.execute('SELECT COUNT(*) n FROM purchases').fetchone()['n']
        return render_template('index.html',scenarios=scenarios,customers=customers,purchases=purchases,total=total)
    @app.route('/rules',methods=['GET','POST'])
    def rules():
        if request.method=='POST':
            try:
                name=val('name'); b=percent('bonus_percent'); cap=percent('cap_percent'); cost=percent('cost_percent'); growth=D(val('growth_percent'))
                if growth<0: raise ValueError('Прирост заказов не может быть отрицательным.')
                with connection() as c: c.execute('INSERT INTO scenarios(name,bonus_percent,cap_percent,cost_percent,growth_percent) VALUES(?,?,?,?,?)',(name,str(b),str(cap),str(cost),str(growth)))
                flash('Сценарий правил создан.','success'); return redirect(url_for('rules'))
            except sqlite3.IntegrityError: flash('Сценарий с таким названием уже существует.','error')
            except ValueError as e: flash(str(e),'error')
        with connection() as c: rows=c.execute('SELECT * FROM scenarios ORDER BY id DESC').fetchall()
        return render_template('rules.html',rows=rows)
    @app.post('/rules/<int:rid>/delete')
    def delete_rule(rid):
        with connection() as c:
            try: c.execute('DELETE FROM scenarios WHERE id=?',(rid,)); flash('Сценарий удалён.','success')
            except sqlite3.IntegrityError: flash('Нельзя удалить сценарий, используемый покупками.','error')
        return redirect(url_for('rules'))
    @app.route('/customers',methods=['GET','POST'])
    def customers():
        if request.method=='POST':
            try:
                name=val('name'); bal=money(D(val('opening_balance')))
                if bal<0: raise ValueError('Начальный баланс не может быть отрицательным.')
                with connection() as c: c.execute('INSERT INTO customers(name,opening_balance) VALUES(?,?)',(name,str(bal)))
                flash('Покупатель добавлен.','success'); return redirect(url_for('customers'))
            except ValueError as e: flash(str(e),'error')
        with connection() as c:
            rows=c.execute('''SELECT c.*, COALESCE((SELECT p.balance_after FROM purchases p WHERE p.customer_id=c.id ORDER BY p.purchased_on DESC,p.id DESC LIMIT 1),c.opening_balance) balance FROM customers c ORDER BY c.id DESC''').fetchall()
        return render_template('customers.html',rows=rows)
    @app.post('/customers/<int:cid>/delete')
    def delete_customer(cid):
        with connection() as c:
            try: c.execute('DELETE FROM customers WHERE id=?',(cid,)); flash('Покупатель удалён.','success')
            except sqlite3.IntegrityError: flash('Нельзя удалить покупателя с историей покупок.','error')
        return redirect(url_for('customers'))
    @app.route('/purchases',methods=['GET','POST'])
    def purchases():
        if request.method=='POST':
            try:
                d=val('purchased_on'); date.fromisoformat(d)
                cid=int(val('customer_id')); sid=int(val('scenario_id')); amount=money(D(val('amount'))); req=money(D(val('requested_bonus')))
                if amount<=0: raise ValueError('Сумма покупки должна быть больше нуля.')
                if req<0: raise ValueError('Запрос списания не может быть отрицательным.')
                with connection() as c:
                    customer=c.execute('SELECT * FROM customers WHERE id=?',(cid,)).fetchone(); scenario=c.execute('SELECT * FROM scenarios WHERE id=?',(sid,)).fetchone()
                    if not customer or not scenario: raise ValueError('Выберите существующего покупателя и сценарий.')
                    prev=c.execute('SELECT purchased_on,balance_after FROM purchases WHERE customer_id=? ORDER BY purchased_on DESC,id DESC LIMIT 1',(cid,)).fetchone()
                    if prev and d < prev['purchased_on']: raise ValueError('Дата новой покупки не может быть раньше последней покупки этого клиента. Добавляйте покупки в хронологическом порядке.')
                    balance=D(prev['balance_after']) if prev else D(customer['opening_balance'])
                    result=calc(amount,balance,req,scenario['bonus_percent'],scenario['cap_percent'],scenario['cost_percent'])
                    c.execute('INSERT INTO purchases(purchased_on,customer_id,amount,requested_bonus,scenario_id,used_bonus,earned_bonus,revenue,cost,contribution,balance_after) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(d,cid,str(amount),str(req),sid,*[str(result[k]) for k in ('used','earned','revenue','cost','contribution','balance')]))
                flash(f"Покупка сохранена: списано {fmt(result['used'])} ₽, начислено {fmt(result['earned'])} ₽.",'success'); return redirect(url_for('purchases'))
            except (ValueError,InvalidOperation) as e: flash(str(e),'error')
            except sqlite3.IntegrityError: flash('Не удалось сохранить покупку: проверьте выбранные данные.','error')
        with connection() as c:
            customers=c.execute('SELECT * FROM customers ORDER BY name').fetchall(); scenarios=c.execute('SELECT * FROM scenarios ORDER BY name').fetchall()
            rows=c.execute('''SELECT p.*,c.name customer,s.name scenario FROM purchases p JOIN customers c ON c.id=p.customer_id JOIN scenarios s ON s.id=p.scenario_id ORDER BY p.purchased_on DESC,p.id DESC''').fetchall()
            journals=[]
            for cu in customers:
                entries=c.execute('SELECT * FROM purchases WHERE customer_id=? ORDER BY purchased_on,id',(cu['id'],)).fetchall()
                journals.append({'customer':cu,'entries':entries,'balance':entries[-1]['balance_after'] if entries else cu['opening_balance']})
        return render_template('purchases.html',customers=customers,scenarios=scenarios,rows=rows,journals=journals)
    @app.post('/purchases/<int:pid>/delete')
    def delete_purchase(pid):
        with connection() as c:
            p=c.execute('SELECT * FROM purchases WHERE id=?',(pid,)).fetchone()
            if p:
                # Rebuild following balances for this customer under each purchase's stored scenario.
                c.execute('DELETE FROM purchases WHERE id=?',(pid,))
                cu=c.execute('SELECT * FROM customers WHERE id=?',(p['customer_id'],)).fetchone(); bal=D(cu['opening_balance'])
                items=c.execute('''SELECT p.*,s.bonus_percent,s.cap_percent,s.cost_percent FROM purchases p JOIN scenarios s ON s.id=p.scenario_id WHERE p.customer_id=? ORDER BY p.purchased_on,p.id''',(p['customer_id'],)).fetchall()
                for x in items:
                    z=calc(x['amount'],bal,x['requested_bonus'],x['bonus_percent'],x['cap_percent'],x['cost_percent']); bal=z['balance']
                    c.execute('UPDATE purchases SET used_bonus=?,earned_bonus=?,revenue=?,cost=?,contribution=?,balance_after=? WHERE id=?',(str(z['used']),str(z['earned']),str(z['revenue']),str(z['cost']),str(z['contribution']),str(z['balance']),x['id']))
                flash('Покупка удалена, последующие балансы пересчитаны.','success')
        return redirect(url_for('purchases'))
    @app.get('/comparison')
    def comparison():
        with connection() as c:
            scenarios=c.execute('SELECT * FROM scenarios ORDER BY id').fetchall(); purchases=c.execute('''SELECT p.*,c.name customer FROM purchases p JOIN customers c ON c.id=p.customer_id ORDER BY p.purchased_on,p.id''').fetchall()
            customers=c.execute('SELECT * FROM customers').fetchall()
        results=[]
        for s in scenarios:
            balances={x['id']:D(x['opening_balance']) for x in customers}; total_rev=Decimal(0); total_cost=Decimal(0); total_contrib=Decimal(0); total_used=Decimal(0); total_earned=Decimal(0)
            for p in purchases:
                z=calc(p['amount'],balances[p['customer_id']],p['requested_bonus'],s['bonus_percent'],s['cap_percent'],s['cost_percent']); balances[p['customer_id']]=z['balance']; total_rev+=z['revenue']; total_cost+=z['cost']; total_contrib+=z['contribution']; total_used+=z['used']; total_earned+=z['earned']
            base_count=len(purchases); growth=D(s['growth_percent']); expected=total_contrib*(Decimal(1)+growth/Decimal(100))
            base_revenue=sum((D(p['amount']) for p in purchases),Decimal(0)); base_cost=base_revenue*D(s['cost_percent'])/Decimal(100); base_contribution=money(base_revenue-base_cost)
            results.append({'scenario':s,'revenue':money(total_rev),'cost':money(total_cost),'contribution':money(total_contrib),'used':money(total_used),'earned':money(total_earned),'expected':money(expected),'count':base_count,'growth':growth,'balances':balances,'base_revenue':money(base_revenue),'base_cost':money(base_cost),'base_contribution':base_contribution})
        base=results[0]['base_contribution'] if results else Decimal(0)
        return render_template('comparison.html',results=results,base=base,purchase_count=len(purchases))
    @app.cli.command('seed-demo')
    def seed_demo():
        with connection() as c:
            if c.execute("SELECT 1 FROM demo_marker WHERE key='seed_v1'").fetchone(): print('Демо-данные уже загружены; повторный запуск пропущен.'); return
            if c.execute('SELECT COUNT(*) n FROM purchases').fetchone()['n'] or c.execute('SELECT COUNT(*) n FROM customers').fetchone()['n'] or c.execute('SELECT COUNT(*) n FROM scenarios').fetchone()['n']:
                print('База содержит рабочие данные. Демо-набор не загружен, чтобы ничего не смешивать.'); return
            sc=[]
            for row in [('Стандартная программа',5,20,60,10),('Повышенная лояльность',8,30,60,15)]:
                cur=c.execute('INSERT INTO scenarios(name,bonus_percent,cap_percent,cost_percent,growth_percent) VALUES(?,?,?,?,?)',(row[0],*map(str,row[1:]))); sc.append(cur.lastrowid)
            names=['Анна Смирнова','Иван Петров','Мария Кузнецова','Дмитрий Волков','Елена Соколова']; ids=[]
            for i,n in enumerate(names): ids.append(c.execute('INSERT INTO customers(name,opening_balance) VALUES(?,?)',(n,str([100,0,250,50,150][i]))).lastrowid)
            # Four sequential purchases per buyer = 20 synthetic records.
            from datetime import date,timedelta
            start=date(2026,11,1)
            for i,cid in enumerate(ids):
                bal=D([100,0,250,50,150][i])
                for j in range(4):
                    amount=Decimal(800+i*125+j*100); requested=Decimal([150,200,100,250][j]); sid=sc[(i+j)%2]; sr=c.execute('SELECT * FROM scenarios WHERE id=?',(sid,)).fetchone()
                    z=calc(amount,bal,requested,sr['bonus_percent'],sr['cap_percent'],sr['cost_percent']); bal=z['balance']; d=(start+timedelta(days=i*3+j*5)).isoformat()
                    c.execute('INSERT INTO purchases(purchased_on,customer_id,amount,requested_bonus,scenario_id,used_bonus,earned_bonus,revenue,cost,contribution,balance_after) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(d,cid,str(amount),str(requested),sid,*[str(z[k]) for k in ('used','earned','revenue','cost','contribution','balance')]))
            c.execute("INSERT INTO demo_marker(key,value) VALUES('seed_v1','loaded')"); print('Загружено: 5 покупателей, 20 покупок, 2 сценария. Все данные учебные и вымышленные.')
    @app.get('/health')
    def health(): return {'status':'ok'}
    return app

app=create_app()
if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 5000)), debug=False)
