# Bank feeds app

## What it is for

This app brings bank lines from your own account at SimpleFIN.
You do not need a statement file.
The lines wait in the app until you import them.

## A typical day

You fetch the latest bank lines in the morning.
You import them into a draft statement.
You match that statement in the Bank app.

## What you ask the chat

- "Fetch the latest bank lines."
- "List the staged bank lines."
- "Import the staged lines for Operating."
- "Link this bank account to Operating."

## What the card shows

Fetching lines posts nothing.
The import card makes a draft statement only.
Nothing reaches your books from a fetch or an import.
Read the import card. Click Yes, go ahead only if it is right.

## What it needs

The Bank app is on.
You switch this app on in the chat.
You have your own SimpleFIN account.
You give its access address outside the chat.
You link each provider account to a bank account in your books.

## Limits

Staged lines are not in your books.
You can fetch at most 4 times a day.
The app also fetches by itself in the morning run,
once a day at most, and only when you have not fetched yet that day.
Testing the access address uses one fetch.
Lines that came in later than a closing do not change it. If a line of a closed month is missing from your books,
open that statement again in the Bank app, and close it again after you match the line.
A fetch never posts to your books.

This app connects to SimpleFIN. Nothing from your books goes there.
This app is off when books start. It needs the Bank app.
