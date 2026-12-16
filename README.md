# COD Confirm Queue (micro-SaaS v1)

COD orders ko dispatch se pehle confirm/cancel karne ki queue — Pakistan/UAE
COD stores ke liye. WhatsApp drafts sirf un customers ke liye jinhon ne
updates ke liye opt-in diya ho. Owner approve karke khud bhejta hai,
kuch auto-send nahi hota.

## Price
- **$49/month**, 30-day free pilot, pilot ke liye card nahi.
- Billing link pilot khatam honay par lagana hai (Polar product banana baqi hai).

## Run
```bash
cd ~/workspace/30k-plan/cod-confirm
python3 app.py            # PORT env, default 8000
# DB: COD_DB env, default ./cod-confirm.db
```
Python stdlib only — koi dependency nahi.

## Kya bana hai
- **Landing page** — $49/month, fictional example math labeled, koi income
  ya return-rate guarantee nahi.
- **Signup/login** — email + password (PBKDF2 hash), store/owner/phone,
  currency PKR/AED/USD, session cookie.
- **Queue dashboard** — pending confirm (risk par amount ke sath),
  confirmed/shipped/delivered value, cancelled count, confirm rate,
  WhatsApp opt-in count. Status filters: pending / confirmed / cancelled /
  shipped / delivered / returned-RTO / no reply / all.
- **Add order** — customer, phone, product, qty, total amount, city,
  source (Shopify/Woo/Instagram/Facebook/WhatsApp/manual), opt-in checkbox.
- **CSV import** — `name,phone,product,qty,amount,city,opt_in` ek line per
  order. `opt_in=yes` sirf tab jab customer ne waqai haan kaha ho.
- **Order page + 5 WhatsApp drafts** — (1) order confirm YES/NO,
  (2) ek reminder, (3) address confirm, (4) cancel-save baghair dabao,
  (5) shipped update. Har draft mein STOP line hai. Draft wa.me link se
  WhatsApp mein khulta hai, bhejna owner ke hath mein hai.
- **Opt-in gate** — opt-in na ho to drafts bilkul nahi khulte; page par
  warning aur opt-in scripts ka link aata hai.
- **Actions + history** — confirmed / cancelled (reason ke sath) / no reply /
  shipped / delivered / returned-RTO / opt-out (STOP) / wapas pending.
  Har action history mein save hota hai.
- **Opt-in scripts page** — checkout checkbox, thank-you page, parcel card
  aur bio line ka tayyar text.
- **Fictional sample orders** button — 5 demo orders, saaf labeled.

## Consent / honesty rules (built-in)
- Sirf opt-in customers ko WhatsApp; cold blast ka koi rasta nahi
  (number ban ka risk, aur user ka rule: number band nahi karwana).
- Drafts only — auto-send nahi. Ek reminder se zyada nahi.
- STOP aate hi opt-out mark, dobara message nahi.
- Fake urgency/scarcity nahi; customer NO kahe to order cancel,
  cancel-save draft bhi dabao ke baghair hai.
- Sample data fictional labeled; example math guarantee nahi.

## Agle steps (parent ke liye)
1. Deploy (Railway volume/data fix ke sath — Quote Rescue wala hi masla:
   SQLite temporary disk par data loss ka risk, `COD_DB` volume path par
   set karna).
2. Subdomain: `cod.waseemabbas.online` (naya domain nahi, user ka faisla).
3. Polar billing $49/month product (Polar identity/payout/review pehle).
4. Sell: Pakistan COD prospects (15 brands tayyar list mein hain) ko
   WhatsApp COD System offer ke sath ye queue demo dikhao — pehle free
   mini audit, phir pilot. UAE COD stores ko bhi yehi angle.
5. Baad mein: Shopify/Woo webhook se auto order import, courier tracking
   status, multi-staff login. WhatsApp API auto-send tabhi jab official
   opt-in + template approval ho — us se pehle nahi.
