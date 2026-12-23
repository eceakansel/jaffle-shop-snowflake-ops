{#
  dbt-snowflake-ops | Standardized JSON QUERY_TAG Macro
  =============================================================================
  Copy this macro into your dbt project's `macros/` directory (e.g.,
  `macros/set_query_tag.sql`).

  Why:
    Native `EXECUTE DBT PROJECT` spawns individual Snowflake SQL queries per
    model/test. Tagging each query with a structured JSON payload containing
    `invocation_id` and `node_id` allows Module 2 (`observability`) to join
    `DBT_MODEL_EXECUTIONS` deterministically against
    `SNOWFLAKE.ACCOUNT_USAGE.QUERY_ATTRIBUTION_HISTORY` for exact per-model
    credit attribution.

  Note:
    dbt automatically invokes `set_query_tag()` before executing each node if
    a macro with this name exists in your project.
#}

{% macro set_query_tag() -%}
  {% set original_query_tag = get_current_query_tag() %}

  {% if model is defined and model is not none %}
    {% set tag_payload = {
      'app': 'dbt-snowflake-ops',
      'project': project_name,
      'target': target.name,
      'invocation_id': invocation_id,
      'node_id': model.unique_id,
      'node_name': model.name,
      'resource_type': model.resource_type,
      'materialization': model.config.materialized if model.config is defined else none,
      'schema': model.schema if model.schema is defined else none,
      'tags': model.tags if model.tags is defined else []
    } %}
    {% set new_query_tag = tojson(tag_payload) %}
    {# Snowflake QUERY_TAG limit is 2000 characters #}
    {% if new_query_tag | length > 1950 %}
      {% set compact_payload = {
        'app': 'dbt-snowflake-ops',
        'project': project_name,
        'target': target.name,
        'invocation_id': invocation_id,
        'node_id': model.unique_id,
        'resource_type': model.resource_type
      } %}
      {% set new_query_tag = tojson(compact_payload) %}
    {% endif %}
    {% do run_query("ALTER SESSION SET QUERY_TAG = '" ~ new_query_tag | replace("'", "''") ~ "'") %}
  {% endif %}

  {{ return(original_query_tag) }}
{%- endmacro %}
