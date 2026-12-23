{#
  dbt-snowflake-ops | Multi-Environment + Medallion Database Routing Macro
  =============================================================================
  Copy this file into your dbt project's `macros/` directory.

  Routes models configured with `+database: bronze | silver | gold` in
  `dbt_project.yml` cleanly across `dev`, `uat`, `prod`, and ephemeral `ci`
  (zero-copy PR clone) environments:

    Layer   | dev         | uat         | prod        | ci (PR #42)
    --------|-------------|-------------|-------------|-------------------
    bronze  | DEV_BRONZE  | UAT_BRONZE  | PROD_BRONZE | PROD_BRONZE (RO)
    silver  | DEV_SILVER  | UAT_SILVER  | PROD_SILVER | PROD_SILVER_PR_42
    gold    | DEV_GOLD    | UAT_GOLD    | PROD_GOLD   | PROD_GOLD_PR_42

  Override any layer database explicitly via `--vars`:
    --vars '{"bronze_database":"PROD_BRONZE","silver_database":"PROD_SILVER_PR_42","gold_database":"PROD_GOLD_PR_42"}'
#}

{% macro generate_database_name(custom_database_name=none, node=none) -%}
  {%- set is_ci = (target.name | lower | trim).startswith('ci') -%}
  {%- set env_prefix = var('env_prefix', (target.name | upper | replace('CI_', ''))) | upper | trim -%}
  {%- set layer = (custom_database_name | lower | trim) if custom_database_name is not none else '' -%}

  {%- if layer == 'bronze' -%}
    {{ var('bronze_database', env_prefix ~ '_BRONZE') }}
  {%- elif layer == 'silver' -%}
    {{ var('silver_database', env_prefix ~ '_SILVER') }}
  {%- elif layer == 'gold' -%}
    {{ var('gold_database', env_prefix ~ '_GOLD') }}
  {%- elif is_ci and var('silver_database', none) is not none -%}
    {# Default untagged models in CI into the isolated silver PR clone #}
    {{ var('silver_database') }}
  {%- elif custom_database_name is none -%}
    {{ target.database }}
  {%- else -%}
    {%- if is_ci and var('pr_database', none) is not none -%}
      {{ var('pr_database') }}
    {%- else -%}
      {{ custom_database_name | trim }}
    {%- endif -%}
  {%- endif -%}
{%- endmacro %}
