# Changelog

What changed in ERPClaw for the people who keep their books with it, newest release first.

## 3.2 (2026-12-03)

### Added

- Moving in from your old books: you can bring your chart of accounts, customers, suppliers and items in from CSV files (a spreadsheet, or an export from your old accounting program), then your open invoices and bills, your opening stock and your opening balances from a trial balance. Each file is read back by its name and its columns are matched before anything is recorded. At the end, a check compares each account, the open items and the stock with the source, and you sign the move off.
- A sales order can be changed before anything is delivered: its lines, its delivery date or its discount. Each change keeps the order's number and adds a new revision, so the earlier version stays on record.
- A sales order can be cancelled before anything is delivered.
- A sales order can carry a discount, as a percent or an amount; the invoices made from it take their share.
- A customer can have a shipping address beside the billing address, and a sales order keeps it.
- You can attach files to a sales order and to a delivery note, as to an invoice or a quote.
- The order confirmation and the delivery note are documents you can open, send and keep, like the invoice.
- For people who write plugins: a test kit (`erpclaw-plugin-kit`) that checks one plugin by itself, from its manifest to switching it off and on with data.
- You can set the role of an account with a card.
- Units of measure: you can add a unit with its factor to the base unit of its kind, and give an item its stock, buying and selling units.
- A supplier's full details in one read: its record, payment days, hold and bank accounts; and you can set a supplier's bank account under a label.
- Your company logo on your documents: set it from an uploaded PNG or JPEG file with a card, or take it off.

## 3.1 (2026-12-02)

### Added

- A supplier now has a full record: a code (SUP-0001 onward, or one you type), phone, tax number, currency and payment days. A bill that names no due date or currency is due after the supplier's payment days (30 days when it has none) and is in the supplier's currency.
- You can put a supplier on hold, until a date or until you lift the hold. While a supplier is on hold, no bill can be recorded for it.
- An item can have a code: one you type, or the next free one (ITEM-0001 onward). The item list finds an item by its code and shows its code and status.
- An item can be blocked for sale (refused on new invoices, sales orders and quotes), for buying (refused on goods received) or for both, or discontinued, which blocks both and names the item that replaces it. Orders made before still deliver and invoice, and credit notes still post.
- A customer can have its own payment days (0 to 365). Its invoices are then due that many days after their date, also those made from a sales order, a quote or a recurring schedule; without them, invoices stay due in 30 days.
- Each line of an invoice or a bill, and each expense, can carry up to five tags such as Department: North. The amounts post with their tags, so the tagged-lines list counts them; a cancel keeps the tags, and a credit note takes the tags of the lines it credits.
- Your chart of accounts gains five accounts, each with its role: 1910 Temporary Opening, 1920 Suspense, 2180 Credit Card Payable, 5220 Purchase Price Variance and 5240 Standard Cost Variance. Books that already use one of these numbers keep their own account.
- When you are signed in to the books, a new conversation's start screen shows the line of due work with its Prepare button. Prepare makes the cards and opens the Books inbox, where they wait for your OK.
- `uv run erpclaw-books-create` makes your empty books in a new database in one step, in place of the Python lines in the guide. It runs once: on books that already hold a company it refuses and changes nothing.

### Changed

- The consent card for a hosted model no longer names one provider or points to a private option that does not exist. It says what is sent to the model's provider, and that if you decline, the assistant cannot use that model with your books.
- Under the hood: the model now starts with a short index of the books' tools and loads the tools of one area (invoices, stock, tax and so on) when a request needs them, so each request to the model is smaller. `ERPCLAW_BOOKS_LOADER=off` gives the model the whole list, as before.

### Fixed

- When one attached file and the invoice's or quote's PDF together pass the 10 MB a mail holds, the refusal now names that file and its size, and a total just over the limit no longer reads as 10 MB.
- When the runtime role's rights are not as they should be, the books server no longer tells you to run a command that does not exist; it points to "When something goes wrong" in the guide.
- An invoice's PDF now states its payment terms from its own due date, so it never shows two different terms.

## 3.0.4 (2026-11-26)

### Fixed

- An invoice emailed as you create it, or by a recurring run, now shows the email's amounts in the invoice's own currency.
- Cancelling a draft invoice now clears its tax.
- The chat program never sends a turn to a model or provider that its settings do not name; when the named model cannot be used, it says so and sends nothing.

## 3.0.3 (2026-11-26)

### Changed

- Asking to install a plugin that your books hold but have switched off now tells you it is not switched on, and offers to switch it on.

### Fixed

- A card left unanswered until it expires now ends as Expired, not as Declined. Nothing is posted.
- Undoing a payment now also unlinks the bank statement line it was matched to.
- The total of a list now adds up every matching row.
- A year that is out of range is refused, and so is a payment dated in year 1.

## 3.0.2 (2026-11-26)

### Added

- A Books panel beside the conversation says whether the books changed in it, and for each document a posted card touched shows its type, number, status and total, exactly as the books gave them and never from the model's text. You can fold it.
- ERPClaw has its own start screen: a new conversation shows ERPClaw and your company and, until your first message, a line on what ERPClaw does and four example questions (a click fills in the message and sends nothing). The header shows "Signed in to books as <name>" with Sign out, a help card appears once after your first books sign-in, and each conversation gets its own title instead of "New session".
- Receivables can be filtered by customer or by city. A filter that a figure cannot take is refused, naming the figures that do take it, instead of giving an unfiltered figure under a filtered label.

### Changed

- Claude Haiku 5.5 is now the default chat model. The model picker lists the models your instance can use, and the one you pick is the one used, also when you switch inside a conversation.
- For a books card the chat shows the card only: Yes, No and Change something are its only controls, and Escape still cancels. A model service error shows one plain sentence instead of the provider's own text, and a click on New session before the page is ready is kept and opens one conversation.
- A list now shows as a table of each row's own fields (the first 10 rows, the rest under "Show details") instead of "— —" lines. A read card's Details stays folded and appears only when it holds something the rows do not show.
- When a request reaches the step limit without an answer, the chat ends with: "I stopped here because this request took too many steps. Nothing more was changed. Please ask again in smaller parts."
- The chat's instructions now tell the model to send the books only what you said, and to ask for a change even when it expects the books to refuse it.
- The chat server's allow list holds however the server is started, stored credentials never appear in its answers, and its log of model errors drops anything shaped like a key. The books server's access log hides every token in a web address, and in open mode it refuses every page without its start token and shows that token only on a terminal.
- A consent for a hosted model covers only the wording of the version you approved, and only the owner can resend a message.

### Fixed

- A new conversation's first message now waits (up to 30 seconds) until the books' tools are ready, instead of reaching the model without them. When the books cannot be reached, it ends with "The books are not reachable yet; try again in a moment." and the model is not called.
- If you are signed out while a card waits, the card says "Sign in to answer this card. Your task is still here." and loads again after you sign in, instead of showing "Loading the card" for as long as you stay signed out.
- A bank statement CSV with dates like 2026-11-25 is read correctly whatever your books' date order. When you give no date format, the card shows which format was used and why; when you give one, a row that does not match is refused with its row number. A bank or cash account you name is matched only against the accounts in your books, never guessed from the words you typed.
- A tax name that does not match now comes back with the taxes for that kind of document to choose from, and recording a bill offers purchase taxes only.
- Sales and purchase documents never add two currencies together: a customer statement shows one block per currency, the invoice document names its currency ("Amounts in EUR."), an emailed invoice's card and message use the invoice's currency, and "Owed after this bill" counts foreign bills correctly.
- Cancelling an invoice made from a quote reopens the quote, so it can be converted again, and each conversion is kept on an append-only record. A quote is found by its number only, an ordered quote names its invoice, and an unclear quote offers at most 10 choices, newest first.
- A payment that settles an invoice after a partial write-off now says "now paid".
- Year end: closing the year shows the net at your books' decimal places ("0" on yen books, "0.00" on dollar books), and with an earlier year not closed the trial balance still shows, with a line naming the unclosed years, and is marked not balanced.
- With the exchange-rates plugin switched off, setting an exchange rate makes no network call. The exported bills.csv always has the same columns, currency included.

## 3.0.1 (2026-11-23)

The fixes after the first release, and the parts of the chat that came with them.

### Added

- The chat runs in your web browser: the chat server serves the web app and its own answers on one address on your computer, and refuses to start without a password. The web app shows ERPClaw's name and icon.
- The approval card now also shows inside the chat: the company first, then the rows, warnings, Show details, a countdown, and Yes, No or Change something (with a note of 1 to 500 characters). Your answer goes straight to the books server, never through the model, and the chat program cannot approve a card for you. A consent card shows the same way.
- A Books inbox in the web app lists the cards waiting for your OK and those done today, so a different approver can answer them in the same window. Cards look and work as they do in the chat, and you can sign in to the books, and sign out, from a card inside the chat.
- Reads, receipts and refusals show as cards drawn from what the books returned. A click on one of a refusal's choices fills in your next message and sends nothing.
- Invoices and estimates as PDF files (Letter size on US books, A4 elsewhere) for signed-in people allowed to view them. Emailing an invoice or an estimate attaches its PDF unless you say not to, and the card shows the file's name and size. You can set your company profile and a billing address for these documents.
- Attachments: attach files to invoices, quotes and recurring invoice schedules, and remove or list them. Emailed invoices and quotes carry their files; more than 10 MB together (the PDF included) is refused on the card, before you approve. Converting a quote can copy its files onto the invoice, and mails already sent keep their copy.
- Payment reminders: a reminder mail per invoice when one falls due, which you can stop, sent through one batch card or by hand. A send dated in the future is refused.
- A daily line of due work: at a set hour (8:00 in the company's time zone unless set otherwise) the waiting page and the chat show one line when recurring invoices or payment reminders are due, with a Prepare button that makes the cards for you to approve. The line itself writes nothing to the books, and a skipped day loses nothing.

### Changed

- The chat server answers only a fixed list of the requests the web app needs and refuses everything else. No key and no books token appear in its answers. The web app no longer has terminal, shell, file, settings or project controls: you type messages, and the model gets only the books' tools.
- The web app makes no outside calls of its own: no error reporting, no web search panel, no remote images.
- Books cards stand on their own rows in the conversation instead of inside a folded "Used ..." group. The books sign-in card and a card's problem states use plain sentences, and the chat program's developer tips are gone.
- On the waiting page, an answer that could not be saved now says why (refused, out of date, no longer waiting, too old, not found), and the cards you answered show under Done.

### Fixed

- A draft or cancelled invoice is never emailed: the request is refused.
- Invoice and estimate PDFs, and document reads, show amounts in the document's own currency.
- A card that expires while it is open now shows as expired instead of disappearing.
- A new conversation on a freshly started chat server is no longer refused, and New session uses your instance's default model.
- The ledger shows whole document numbers, and supplier payments and opening entries can be found by their numbers.
- A taken-over bill with tax now counts as one unpaid bill.

## 3.0 (2026-11-22)

The first v3 release: you keep your books by chatting with a model, and a person approves every change.

### Added

- The chat program is opencode at a fixed version with ERPClaw's changes. It never updates itself, the model reads only ERPClaw's own instructions, and its only tools are the books' actions.
- The books server offers the model those actions. A read answers at once. A change only makes a card and writes nothing: nothing reaches the books until a person approves the card on the approval page. The model never approves, and never sees the card's id.
- On a card you answer Yes, No or Change. A Yes names the version of the card you saw, so a page showing an older card cannot approve a newer one. The first answer wins, and No or Change posts nothing.
- The ledger is append-only, and an undo is a reversing entry. Amounts are exact decimals.
- A waiting page lists the cards waiting for you, the cards others prepared that you may approve, and your last 10 decided cards. A card left unanswered expires. People sign in with a one-time code that the owner makes for them; codes and session secrets are kept only as hashes.
- On real books (not test or demo books), no books data goes to a hosted model until a person approves a consent card for that model route.
- Sales: customers, invoices, payments and cancellation; quotes, which never post; customer statements and invoice documents.
- Purchases and expenses: supplier bills, and spending that is already paid.
- Bank: bank accounts, statements and reconciliation, and transfers between bank and cash accounts.
- Journal entries; the ledger lines, with moving a line to another account; the chart of accounts, with adding accounts.
- Tax rates and customer tax exemptions, and a USA pack with the US chart of accounts and checked state sales-tax rates.
- Foreign currency: dated exchange rates for foreign invoices and bills, with optional reference rates from Frankfurter.
- Stock: warehouses, items and the stock ledger, valued by moving average or FIFO; manufacturing with one-level bills of materials.
- Reports; year end (the checklist, locking periods, closing the year and opening the next); and an export of all your books data as a ZIP of CSV files to download.
- Email: new books write each message as a .eml file in a folder instead of sending it. The email plugin sends through your own mail server over SMTP with verified TLS, after you approve a sender-settings card.
