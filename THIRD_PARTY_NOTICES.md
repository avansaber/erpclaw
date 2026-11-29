# Third-party notices

ERPClaw is licensed under GPL-3.0-only. Third-party material carries the terms identified below. [Engine licence](LICENSE)

## Python packages

This table records packages from the engine development environment, including test tools. The runtime section below also covers libraries used by plugins.

| Package | Version | Licence |
|---|---|---|
| aiosmtpd | 1.4.6 | OSI Approved; Apache Software License |
| alembic | 1.20.1 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.16.0 | MIT |
| atpublic | 9.0.0 | Apache Software License |
| attrs | 26.1.0 | MIT |
| beautifulsoup4 | 4.15.0 | MIT License |
| cffi | 2.1.1 | MIT-0 |
| click | 8.5.1 | BSD-3-Clause |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause |
| fonttools | 4.68.0 | MIT |
| fpdf2 | 2.9.0 | LGPL-3.0-only |
| h11 | 0.16.0 | MIT License |
| httpcore2 | 2.16.2 | BSD-3-Clause |
| httpx2 | 2.16.2 | BSD-3-Clause |
| hypothesis | 6.170.12 | MPL-2.0 |
| idna | 3.20 | BSD-3-Clause |
| iniconfig | 2.3.1 | MIT |
| jsonschema | 4.26.0 | MIT |
| jsonschema-specifications | 2025.9.1 | MIT |
| lxml | 6.1.3 | BSD-3-Clause |
| Mako | 1.4.3 | MIT |
| MarkupSafe | 3.0.4 | BSD-3-Clause |
| mcp | 2.3.0 | MIT License |
| mcp-types | 2.3.0 | MIT License |
| ofxparse | 0.21 | MIT License |
| opentelemetry-api | 1.45.2 | Apache-2.0 |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause |
| pillow | 13.0.0 | MIT-CMU |
| pluggy | 1.7.0 | MIT License |
| psycopg | 3.3.6 | LGPL-3.0-only |
| psycopg-binary | 3.3.6 | LGPL-3.0-only |
| pycparser | 3.12 | BSD-3-Clause |
| pydantic | 2.14.1 | MIT |
| pydantic_core | 2.50.1 | MIT |
| Pygments | 2.21.0 | BSD-2-Clause |
| PyJWT | 2.15.1 | MIT |
| pytest | 9.1.1 | MIT |
| python-multipart | 0.0.34 | Apache-2.0 |
| python-stdnum | 2.2 | GNU Lesser General Public License v2 or later (LGPLv2+) |
| referencing | 0.37.0 | MIT |
| rpds-py | 2026.9.1 | MIT |
| six | 1.17.0 | MIT License |
| sortedcontainers | 2.4.0 | Apache Software License |
| soupsieve | 4.1.1 | MIT |
| SQLAlchemy | 2.1.6 | MIT |
| sse-starlette | 3.7.0 | BSD-3-Clause |
| starlette | 1.10.0 | BSD-3-Clause |
| trustme | 1.2.1 | Apache Software License; MIT License |
| truststore | 0.10.5 | MIT |
| typing-inspection | 0.4.4 | MIT |
| typing_extensions | 4.16.0 | PSF-2.0 |
| uvicorn | 0.54.0 | BSD-3-Clause |

## Chat program

ERPClaw builds its chat program from opencode at commit `0ac0d7ee7260c3e711a481ceb4580bb60f4d9dd4`. The following notice covers upstream material used by `chatside/`, including source excerpts in `chatside/patches/`. [opencode source](https://github.com/anomalyco/opencode/tree/0ac0d7ee7260c3e711a481ceb4580bb60f4d9dd4) · [Licence at this revision](https://github.com/anomalyco/opencode/blob/0ac0d7ee7260c3e711a481ceb4580bb60f4d9dd4/LICENSE)

```text
MIT License

Copyright (c) 2025 opencode

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Adapted accounting data

| ERPClaw file | Upstream material and changes | Upstream licence and attribution |
|---|---|---|
| `packages/erpclaw-core/src/erpclaw_core/money.py` | The minor-unit table converts the rounding values for 170 currencies in [Odoo’s currency file](https://github.com/odoo/odoo/blob/65ed21c7215511e0d8673f83402f9ddac809e951/odoo/addons/base/data/res_currency_data.xml) to decimal places. | [LGPL v3](https://github.com/odoo/odoo/blob/65ed21c7215511e0d8673f83402f9ddac809e951/LICENSE). Odoo’s project notice reads “Copyright (c) 2004-2015 Odoo S.A.”. [Copyright file](https://github.com/odoo/odoo/blob/65ed21c7215511e0d8673f83402f9ddac809e951/COPYRIGHT) |
| `packages/erpclaw-core/src/erpclaw_core/migrations/versions/0028_currency_seed.py` | The initial list of currencies in this migration takes 164 currency codes, names and minor units from the [same Odoo file](https://github.com/odoo/odoo/blob/65ed21c7215511e0d8673f83402f9ddac809e951/odoo/addons/base/data/res_currency_data.xml). Six currencies were already present. | [LGPL v3](https://github.com/odoo/odoo/blob/65ed21c7215511e0d8673f83402f9ddac809e951/LICENSE). Odoo’s project notice reads “Copyright (c) 2004-2015 Odoo S.A.”. [Copyright file](https://github.com/odoo/odoo/blob/65ed21c7215511e0d8673f83402f9ddac809e951/COPYRIGHT) |
| `plugins/erpclaw-usa/src/erpclaw_usa/data/usa_chart.json` | The US chart adapts [ERPNext’s US chart](https://github.com/frappe/erpnext/blob/b196c7d39c3334c7764e21d0b86588fd8a2cfa8f/erpnext/accounts/doctype/account/chart_of_accounts/verified/us_chart_of_accounts.json) into 54 accounts with ERPClaw account numbers. | [GPL v3](https://github.com/frappe/erpnext/blob/b196c7d39c3334c7764e21d0b86588fd8a2cfa8f/license.txt). ERPNext identifies Frappe Technologies Pvt. Ltd. as its [publisher](https://github.com/frappe/erpnext/blob/b196c7d39c3334c7764e21d0b86588fd8a2cfa8f/erpnext/hooks.py). The source chart carries no separate copyright line. |

Odoo credits third-party contributors through its source history. Its currency file carries no separate copyright line.

## LGPL runtime libraries

| Dependency | Use in ERPClaw | Upstream licence |
|---|---|---|
| psycopg 3.3.6, including psycopg-binary 3.3.6 | Connects the books engine to PostgreSQL. | [LGPL-3.0-only](https://github.com/psycopg/psycopg/blob/3.3.6/psycopg/LICENSE.txt) |
| fpdf2 2.9.0 | Creates PDF sales documents. | [LGPL-3.0-only](https://github.com/py-pdf/fpdf2/blob/2.9.0/LICENSE) |
| python-stdnum 2.2 | Checks international bank account numbers (IBANs). | [LGPL-2.1-or-later](https://github.com/arthurdejong/python-stdnum/blob/2.2/COPYING), as stated in the [IBAN module](https://github.com/arthurdejong/python-stdnum/blob/2.2/stdnum/iban.py). |
