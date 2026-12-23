# jaffle-shop-snowflake-ops

**Public Jaffle Shop Medallion PoC for native dbt Projects on Snowflake**, paired with the private `dbt-snowflake-ops` ops toolkit (Snowflake Trial + GitHub Free compatible).

---

## Medallion & Multi-Environment Topology

| Layer | `dev` (Local / Feature) | `uat` | `prod` | Promotion PR #N (`ci_uat` / `ci_prod`) |
|---|---|---|---|---|
| **Bronze (Seeds / Raw)** | `DEV_BRONZE.DEV_<USER>_RAW_JAFFLE_SHOP` | `UAT_BRONZE.RAW_JAFFLE_SHOP` | `PROD_BRONZE.RAW_JAFFLE_SHOP` | Read-Only (`UAT_BRONZE` / `PROD_BRONZE`) |
| **Silver (Staging Views)** | `DEV_SILVER.DEV_<USER>_STAGING` | `UAT_SILVER.STAGING` | `PROD_SILVER.STAGING` | Zero-Copy Clone (`<ENV>_SILVER_PR_<N>`) |
| **Gold (Mart Tables)** | `DEV_GOLD.DEV_<USER>_MARTS` | `UAT_GOLD.MARTS` | `PROD_GOLD.MARTS` | Zero-Copy Clone (`<ENV>_GOLD_PR_<N>`) |

---

## Quick Start (Snowflake Trial + GitHub Free)

### 1. Bootstrap Snowflake Ops Infrastructure (from `dbt-snowflake-ops`)
```bash
cd ../dbt-snowflake-ops
cp deploy/ops-config.trial-poc.toml deploy/ops-config.toml
# Edit account_identifier & allowed_recipients, then deploy dev/uat/prod:
python3 deploy/deploy.py --config deploy/ops-config.toml --env all
python3 deploy/deploy.py --config deploy/ops-config.toml --env all --print-github-secrets
```

### 2. Configure GitHub Environments & Pages (in this Public repo)
1. **Settings → Environments:** Create `dev`, `uat`, `prod`, `ci_uat`, `ci_prod` and add the OIDC secrets printed above (`SNOWFLAKE_ACCOUNT`, `SNOWFLAKE_CD_USER` / `SNOWFLAKE_CI_USER`).
2. **Settings → Pages:** Set **Source = GitHub Actions** to publish hosted dbt Docs automatically on push to `main`.

### 3. Local Feature Development (`DEV_<USER>` schema)
```bash
export SNOWFLAKE_ACCOUNT="<orgname-accountname>"
export SNOWFLAKE_USER="<your-snowflake-user>"
dbt deps
dbt build --target dev
```

### 4. Promotion Flow
- Push `develop` → deploys & builds `DBT_PROJECTS_DEV.PROJECTS.JAFFLE_SHOP`
- Open PR `develop → uat` → triggers **Slim CI against UAT** (`ci-promotion.yml`), posts sticky PR summary comment, auto-drops `UAT_*_PR_<N>` clones on close
- Merge to `uat` → deploys & builds `DBT_PROJECTS_UAT.PROJECTS.JAFFLE_SHOP`
- Open PR `uat → main` → triggers **Slim CI against PROD**, then merges into `main` to deploy **PROD** and publish **GitHub Pages dbt Docs** (`docs-pages.yml`)!
