# Tax app

## What it is for

This app holds your tax rates.
It marks customers who pay no tax.
It records tax payments and refunds and shows the sales tax report.

## A typical day

You add a tax rate with its start date.
You mark a customer exempt.
At period end you pay the tax office and record the payment.

## What you ask the chat

- "Add a tax rate called Sales tax at 5 percent from 1 January."
- "Mark Acme as tax exempt."
- "Give all items that have no tax yet the tax VAT in."
- "The normal tax of these books is VAT on."
- "Cable is bought with the tax Input VAT." (an item holds a tax for purchases; not in US books)
- "Record a tax payment of 1,200 dollars."
- "Show the sales tax report for last month."

## What the card shows

The card shows the rate, its kind and its dates.
The card that sets the tax of an item shows, for each item, what it held and what it holds now.
A tax with two forms, one with the tax in the price and one with the tax on top, is a pair. A pair that your books know is kept. A new pair is a row of its own on the card.
A new rate changes both forms of a pair, and the card names both. Say that it is for one form only, and the card says which form keeps its old rate.
The card also names each repeating invoice that keeps another tax or none.
A payment card shows the tax and the amount paid.
It also shows what you owe before the payment and after it.
These are the balance of the tax account.
It warns when a payment is more than you owe. A refund gets no such warning.
The sales tax report shows what you owed before, the tax of the period, what you paid, other entries, and what you owe at the end. It also shows the sales without a tax: all invoices less credit notes of the period before tax, less every taxed line, a line at 0% included. It also shows the purchases without a tax: all bills less supplier's credits of the period before tax, less every taxed line. Goods received without a bill and costs booked from a bank line are not in it, and neither are income typed in without an invoice and the sale of an asset.
Other entries are lines on the tax account that no tax document, opening or payment made, such as a journal entry or a customer deposit held there.
They show only when they are not 0.00.
What you owe at the end is the balance of the tax account on the last day of the period, with the accounts merged into it.
The figure "Tax owed" says the same.
Read the card. Click Yes, go ahead only if it is right.

## What it needs

Each rate names its account and its validity dates.

## Limits

This app stores rates and payments.
It does not file a tax return.
It does not send money to a tax office.
Tax on an invoice or bill is worked out from the dated rates on its lines.
The sale of an asset takes no tax. When tax is due on it, make an invoice for the sale with its tax, and name the income line of that invoice as the money of the sale.

This app is on when books start.
