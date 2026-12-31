# Currency app

## What it is for

This app stores exchange rates for foreign money.
Use the rates on foreign invoices and bills.
At a period end, you revalue open foreign amounts still owed.

## A typical day

A customer invoice is in euros.
You store the rate for that date.
At month end, you revalue what customers still owe in euros.

## What you ask the chat

- "Set the euro rate from 1 November to 1.09."
- "Revalue the open foreign balances at 30 November."
- "Show the exchange revaluation report."

## What the card shows

The rate card shows the currency, the rate and its start date.
With no figure given, it shows the day of the reference rate it took.
A rate you type more than 5% away from its base waits for the owner. The base is today's reference rate when the Exchange rates app gives one, else the last rate stored on or before the rate's day. With no base, the rate waits for the owner.
An entry at a rate you name always asks for a Yes; its card warns when that rate is more than 5% away from the stored rate.
The revaluation card shows each customer and supplier difference.
The revaluation report shows the total gain or loss.
Read it. Click Yes, go ahead only if it is right.

## What it needs

A dated rate for each foreign currency.
For a revaluation, a manager or the owner approves.
The revaluation date is the last day of a period.
That day is not in the future.

## Limits

This app does not fetch a rate by itself.
When you give no figure and the Exchange rates app is on, the rate card takes a reference rate.
It is the reference rate of the start date, or the last one before it, such as the Friday for a Sunday.
When there is none for that day, the chat asks you for the rate.
It never takes the newest rate for an earlier day.
The revaluation reverses itself with a mirror dated the next day.
The revaluation locks your books through its date.
There is no undo action for a revaluation run.
An invoice in a foreign currency cannot be given a credit note, a discount or a write-off yet.
If it has goods, you can cancel it only until that item's stock in that warehouse moves again; after that, only once each later movement is undone.
The card that makes the invoice says so. Check its lines before you click Yes, go ahead, and cancel the invoice at once if it is wrong.

This app is on when books start.
