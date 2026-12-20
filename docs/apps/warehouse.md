# Warehouse app

## What it is for

This app works inside one warehouse.
You set bins, pick goods for a sales order and pack them.
You print labels for goods and for bins.

## A typical day

You make a pick list for a sales order.
A picker confirms what was picked.
You pack the goods and show the packing slip.

## What you ask the chat

- "Add bin A1 to Main."
- "Make a pick list for order SO-1001."
- "Show the pick list."
- "Pack the picked goods for SO-1001."
- "Show the labels for bin A1."

## What the card shows

Cards say that picking and packing post nothing.
A pick card shows what to take from each bin and lot.
The delivery posts the stock move, not the pick list.
Read the card. Click Yes, go ahead only if it is right.

## What it needs

You switch this app on in the chat.
The Stock app and the Sales app are on.
The warehouse is in the Stock app.
A pick list needs a sales order.

## Limits

Picking moves no stock and posts nothing.
Packing moves no stock and posts nothing.
Moving goods between bins posts nothing.
The warehouse total stays the same.
A pick list takes free stock only.
A done pick list never cancels.

This app is off when books start. It needs the Stock and Sales apps.
