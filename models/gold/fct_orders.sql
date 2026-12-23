{% set payment_methods = ['credit_card', 'coupon', 'bank_transfer', 'gift_card'] %}

with orders as (
    select * from {{ ref('stg_orders') }}
),

payments as (
    select * from {{ ref('stg_payments') }}
),

order_payments as (
    select
        order_id,
        {% for method in payment_methods %}
        sum(case when payment_method = '{{ method }}' then amount_usd else 0 end) as {{ method }}_amount_usd,
        {% endfor %}
        sum(amount_usd) as total_amount_usd
    from payments
    group by 1
)

select
    o.order_id,
    o.customer_id,
    o.order_date,
    o.status,
    {% for method in payment_methods %}
    coalesce(p.{{ method }}_amount_usd, 0) as {{ method }}_amount_usd,
    {% endfor %}
    coalesce(p.total_amount_usd, 0) as amount_usd
from orders o
left join order_payments p
    on o.order_id = p.order_id
