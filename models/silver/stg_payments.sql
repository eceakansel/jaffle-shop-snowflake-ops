with source as (
    select * from {{ source('jaffle_shop_bronze', 'raw_payments') }}
)

select
    id as payment_id,
    order_id,
    payment_method,
    -- Convert cents to USD dollars
    cast(amount as number(18, 2)) / 100.0 as amount_usd
from source
