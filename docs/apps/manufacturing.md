# Manufacturing app

## What it is for

This app saves what each product is made of.
You build kits and make finished goods on work orders.
You set work centers and the steps each job runs on.

## A typical day

You save the recipe for a kit.
You build 10 kits from stock.
You release a work order and complete good units as you make them.

## What you ask the chat

- "Save a recipe for Kit A: two boards and one case for each kit."
- "Build 10 kits of Kit A."
- "Make a work order for 20 Kit A and release it."
- "Complete 12 good units on WO-1001, with 1 scrapped."
- "List the bills of materials."

## What the card shows

Cards say when they move no stock and post nothing.
A completion card shows good units, scrapped units and finished value.
Scrapped units show with no value of their own.
Read the card. Click Yes, go ahead only if it is right.

## What it needs

You switch this app on in the chat.
The Stock app is on.
Your items and warehouse are in the Stock app.
A work order needs a recipe revision or lines you give by hand.

## Limits

Saving a recipe posts nothing and moves no stock.
The finished item cannot be its own part.
A part cannot repeat on one recipe.
A loop in a recipe is refused.
A draft work order cannot be completed. Release it first.
Logging time on a closed work order warns that the cost will not enter finished cost.
Cancelling a work order reverses every completion.
There is no undo for one part of a work order on its own.

This app is off when books start. It needs the Stock app.
