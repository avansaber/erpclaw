# Online payments app

## What it is for

This app puts a pay link on an open invoice.
Your customer pays by card through your own account.
Each day the books server runs, it checks for card payments and keeps what it finds apart. You can ask for a check at any time.
You post what they found in one card.

## A typical day

You make a pay link for an open invoice.
You send the link to the customer.
Later the daily check, or your own, has found what arrived. You post it.

## What you ask the chat

- "Set up online payments."
- "Make a pay link for invoice 1042."
- "List the pay links."
- "Check for card payments."
- "Post the staged card results."

## What the card shows

The card shows the invoice, amount and currency for a pay link.
Checking posts nothing.
Staged results wait for one posting card with payments and fees.
Read the card. Click Yes, go ahead only if it is right.

## What it needs

You switch this app on in the chat.
The Sales app and the Chart app are on.
You have your own Stripe account, your own PayPal account, or both.
You give the key for each one outside the chat.
The invoice is open.

## Limits

A link asks for one payment of one open invoice.
Only the invoice number, amount and currency go to the provider.
For PayPal, the customer name and email also go.
The check brings payments, refunds, disputes and payouts from Stripe.
The check brings new payments from PayPal.

This app connects to Stripe and to PayPal.
This app is off when books start. It needs the Sales and Chart apps.
