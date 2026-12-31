# Sales app

## What it is for

This app invoices your customers.
It holds sales orders, deliveries and payments received.
It handles credit notes, refunds and repeating invoices.

## A typical day

You take a sales order for goods to deliver later.
You deliver the goods and invoice the customer.
The customer pays and you record the payment.

## What you ask the chat

- "Invoice Acme Ltd for 3 hours of consulting at 150 dollars an hour."
- "Take a sales order from Acme for 10 boards."
- "Deliver order SO-1001."
- "Record a payment of 450 dollars from Acme."
- "Make the repeating invoices that are due."

## What the card shows

The card shows the customer, lines, tax, total and due date.
Each line is priced the same way on an order, an invoice, a quote and a repeating invoice:
the price you said, else the price list the customer is on, else the item's own price.
When a price list gave a rate, the card says so: "Gold: Harbor Cafe is on the Gold price list."
An invoice takes the date and the due date you say, from the first day of your books up to today in an open month, and not before the last move of its stock or the last delivery it bills; the card says "Date 5 Nov 2026, due 5 Dec 2026." and, when that day has passed, "The due date is already past."
A payment card shows which invoices it pays.
Read it. Click Yes, go ahead only if it is right.
To stop it, click No. Nothing is saved.

## What it needs

The Sales quotes app is on.
The customer and the items are in your books first.
A delivery from stock needs the Stock app and stock on hand.

## Limits

A quote is not an invoice. Converting a quote is a separate card.
A price list keeps only its latest rate for an item. A new invoice, quote or order takes the rate of today.
A repeating invoice that exists keeps the rates it stored, and an invoice made from an order bills the order's rates.
A new price list rate does not change them. To change a repeating invoice, change its items. The card that puts a customer on a price list names the repeating invoices that keep their price, each with its rate.
An order or a quote line made before 3.15.0 does not know whether its rate came from a price list. Its invoice reads the rate as the item's own price when it is that price, and the answer says so. Name the tax on the invoice when that is not what you meant.
You can change a sales order only before anything is delivered.
A refund you record yourself comes from money the customer paid that is not used yet. When a payment is undone after part of it was refunded, the customer owes that part: their money ahead in the books currency, held or next to come, covers it first, and the answer of a payment you record says so.
Money given back on an invoice (a card refund, a return at the till, a credit note with its money) stands on that invoice: it owes that money again, and the payment, its bank line and a closed bank statement stay as they are.
A refund takes the payment's money that is not used yet first, then the invoice. When a payment paid two invoices and a part could come off either, the card asks which one.
A refund is dated on the day of its payment or later.
The invoice page and the PDF show "Paid" and "Given back" as two rows: 21.60 paid and 10.80 given back owe 10.80. The lists of a past day (open invoices, what was paid by a day, the export) count each refund on its own day.
An invoice with money kept and the rest credited says "paid". A written-off invoice takes no refund, credit note or undo until its write-off is undone.
A deposit goes back as a whole by a credit note, while no final invoice takes it off. A credit of everything on a final invoice puts its deposit back on its account: "Deposit INV-1 stands again: 50.00 on 2160 Customer Deposits. Credit INV-1 to give it back." A credit of a part of a final never touches the deposit and comes to no more than the final still comes to. The quote stays ordered, so a new quote needs a new deposit.
Undo actions need the reverse right.
A bookkeeper prepares these cards. Routine sales entries within the owner's
posting limit can post with no approver, except an invoice whose card warns
of a second issue of goods or asks about its sales tax: no tax where one is due,
a line that misses its tax, a form of a tax that was guessed, two rates of one tax,
a tax named for an exempt customer, or a draft that charges a tax
for a customer who is exempt now.
Other entries need a manager or the owner.

This app is on when books start. It needs the Sales quotes app.
