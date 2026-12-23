with source as (
    select * from {{ source('jaffle_shop_bronze', 'raw_customers') }}
)

select
    id as customer_id,
    first_name,
    last_name
from source
