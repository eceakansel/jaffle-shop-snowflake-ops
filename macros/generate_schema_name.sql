{#
  dbt-snowflake-ops | Multi-Environment Schema Routing Macro
  =============================================================================
  Copy alongside `generate_database_name.sql` into your dbt project's `macros/`.

  Behavior:
    - `dev`  : Routes all models into the developer's personal schema
               (e.g., `DEV_ECEAKANSEL` or `DEV_ECEAKANSEL_MARTS`) — automatically
               populated via `env.yml` in Snowflake Workspaces or `$USER` /
               `DBT_USER_SCHEMA` when locally testing with dbt CLI so feature
               branches never collide across developers.
    - `ci`   : When `clone-mode: 'database'`, uses canonical schemas inside the
               isolated PR clone DBs (`UAT_SILVER_PR_42.<custom_schema>`).
               When `clone-mode: 'schema'`, prefixes with `PR_<N>` (`PR_42_<custom_schema>`).
    - `uat` / `prod` : Uses clean canonical schemas (`<custom_schema>` or `target.schema`).
#}

{% macro generate_schema_name(custom_schema_name=none, node=none) -%}
  {%- set default_schema = target.schema | trim -%}
  {%- set env_name = target.name | lower | trim -%}

  {%- if env_name == 'dev' -%}
    {%- if custom_schema_name is none -%}
      {{ default_schema }}
    {%- else -%}
      {{ default_schema }}_{{ custom_schema_name | trim }}
    {%- endif -%}

  {%- elif env_name.startswith('ci') and var('ci_schema_isolation', false) -%}
    {%- set pr_prefix = var('pr_schema', default_schema) | trim -%}
    {%- if custom_schema_name is none -%}
      {{ pr_prefix }}
    {%- else -%}
      {{ pr_prefix }}_{{ custom_schema_name | trim }}
    {%- endif -%}

  {%- else -%}
    {%- if custom_schema_name is none -%}
      {{ default_schema }}
    {%- else -%}
      {{ custom_schema_name | trim }}
    {%- endif -%}
  {%- endif -%}
{%- endmacro %}
