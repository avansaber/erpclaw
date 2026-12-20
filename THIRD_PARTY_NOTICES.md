# Third-party notices

ERPClaw is licensed under GPL-3.0-only. Third-party material carries the terms identified below. [Engine licence](LICENSE)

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
| `packages/erpclaw-core/src/erpclaw_core/money.py` | The minor-unit table holds 178 currency codes. The decimal places of 170 of them were first converted from the rounding values in [Odoo’s currency file](https://github.com/odoo/odoo/blob/65ed21c7215511e0d8673f83402f9ddac809e951/odoo/addons/base/data/res_currency_data.xml), and they are unchanged. | [LGPL v3](https://github.com/odoo/odoo/blob/65ed21c7215511e0d8673f83402f9ddac809e951/LICENSE). Odoo’s project notice reads “Copyright (c) 2004-2015 Odoo S.A.”. [Copyright file](https://github.com/odoo/odoo/blob/65ed21c7215511e0d8673f83402f9ddac809e951/COPYRIGHT) |
| `packages/erpclaw-core/src/erpclaw_core/migrations/versions/0028_currency_seed.py` | The initial list of currencies in this migration takes 164 currency codes, names and minor units from the [same Odoo file](https://github.com/odoo/odoo/blob/65ed21c7215511e0d8673f83402f9ddac809e951/odoo/addons/base/data/res_currency_data.xml). Six currencies were already present. | [LGPL v3](https://github.com/odoo/odoo/blob/65ed21c7215511e0d8673f83402f9ddac809e951/LICENSE). Odoo’s project notice reads “Copyright (c) 2004-2015 Odoo S.A.”. [Copyright file](https://github.com/odoo/odoo/blob/65ed21c7215511e0d8673f83402f9ddac809e951/COPYRIGHT) |
| `plugins/erpclaw-usa/src/erpclaw_usa/data/usa_chart.json` | The US chart adapts [ERPNext’s US chart](https://github.com/frappe/erpnext/blob/b196c7d39c3334c7764e21d0b86588fd8a2cfa8f/erpnext/accounts/doctype/account/chart_of_accounts/verified/us_chart_of_accounts.json) into 62 accounts with ERPClaw account numbers. | [GPL v3](https://github.com/frappe/erpnext/blob/b196c7d39c3334c7764e21d0b86588fd8a2cfa8f/license.txt). ERPNext identifies Frappe Technologies Pvt. Ltd. as its [publisher](https://github.com/frappe/erpnext/blob/b196c7d39c3334c7764e21d0b86588fd8a2cfa8f/erpnext/hooks.py). The source chart carries no separate copyright line. |

Odoo credits third-party contributors through its source history. Its currency file carries no separate copyright line.
