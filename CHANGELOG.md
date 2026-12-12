# Changelog

What changed in ERPClaw for the people who keep their books with it, newest release first.

## 3.4.5 (2026-12-10)

### Added

- A purchase order line for stock can name the warehouse its goods go to, also a line you add when you change the order. A line that names none takes the item's own warehouse.
- Importing a bank statement file can leave lines out with skip, each named by its date, amount and text.

### Fixed

- Aged payables and the bills export now take supplier credits off what a bill owes. In aged payables, the part of a credit that no bill has taken shows as a row of its own, so the total matches what you owe your suppliers.
- The customer statement now shows discounts given after an invoice and what the customer owed when your books started, as you entered it in your opening position, so it closes at what the customer owes.
- A credit note with tax for an item with serial numbers now takes the serial its card showed back into stock. Before, its approval was refused.
- Reorder proposals now count what is already on order, so an item you have ordered is no longer proposed again. An order made from the proposals keeps each line's warehouse, and receiving an order with no warehouse named puts the goods in the warehouse its lines name.
- A statement file that holds a bank line already stored from the feed, from another file or earlier in the same file now shows it on the card as a possible repeat, and you can leave it out with skip. Posting an unmatched bank line that may repeat another one now warns on its card.
- A payout that fails or is canceled after a check first read it no longer posts to your bank account. The check now reads a payout again until it has arrived.
- Closing the year now compares the stock with every inventory account, not only account 1300, and a refusal names each account it read.
- The bills export now shows what a bill that took over a goods receipt still owes after its payments, and the supplier purchase history and purchase order status count the payments on such bills.

## 3.4.4 (2026-12-09)

### Added

- Give a bin a barcode of its own with add_barcode. Wherever a line names a bin, the bin's barcode works too, and a bin's barcode scanned where an item is expected is refused with the bin's name.
- A purchase receipt can put each line away into a bin, and a return to the supplier can name the bin the goods leave. A return with no bin now takes the stock outside bins when that covers it, instead of stopping while other bins hold the item.

### Fixed

- Bins can no longer hold more of an item than the warehouse has.
- A sales invoice refused because the goods are in a bin now says to move them out of the bin first.
- A count sheet line that names one bin now says when its plan counted the whole warehouse.
- Moving in open invoices or bills now asks which party a near name means on the card, before you approve it.
- A refund or a chargeback of an invoice paid by hand now says why it cannot post, instead of waiting for ever.

## 3.4.3 (2026-12-06)

### Fixed

- A count sheet line that names a bin but no lot, for an item that has stock in lots, now counts only the stock outside the lots in the warehouse; the bin you name takes the difference, and a loss is no longer taken from the lots.
- A stock count or a count sheet with two lines of the same item that both differ from the books, such as two lots both short, no longer fails; each difference is posted.

## 3.4.2 (2026-12-06)

### Fixed

- A count sheet line that names no lot and no bin, for an item that has stock in lots, now counts only the stock outside the lots, so a loss is no longer taken from the lots.
- A second landed cost on another receipt of the same item no longer counts the units still on hand again: those units go to the newest receipts first, across every landed cost.
- A supplier bill line that a landed cost used can no longer get an item from a purchase order, so a later supplier credit cannot take that cost back from expenses while the stock keeps it.

## 3.4.1 (2026-12-06)

### Fixed

- A credit note on an invoice with a discount now gives back the discounted price, also for an invoice made from a discounted sales order.
- A credit note on an invoice whose prices include tax now gives back the price that was paid, not the price with the tax added again.
- Recurring invoices with a percent discount are now made on their due day; before, the whole run of due invoices was refused.
- A stock count or a count sheet that names a lot now counts that lot only, and a loss is taken from that lot at its cost. In a warehouse with bins, the bin you name takes the difference.
- A landed cost over several receipts now counts each unit still on hand once, so its receipts no longer put the same units into the stock value twice.
- A card payment in another currency now posts its fee and any chargeback in your books' currency at the payment's rate, and its card shows each amount in its own currency.
- A purchase receipt or a return given in another unit, such as boxes, now counts and values the order's units.
- A supplier bill that a landed cost used can no longer be cancelled. The refusal names the landed cost, and says that ERPClaw cannot undo a landed cost yet.
- Two or more taxes included in one price now share one base, so the income and each tax on the line are right.
- Moving in open invoices or bills no longer posts a row to a customer or supplier whose name only comes close to the name in the file. The card lists those rows, and you say which party each one means.

## 3.4 (2026-12-05)

### Added

- Bins: add bins to a warehouse, rename a bin or mark an empty bin inactive, move stock from one bin to another, and see what each bin holds.
- Put-away into bins: in a warehouse that has bins, goods received can go straight into a bin, and a stock move, count, count sheet or write-off names the bin of each line when the item is kept in bins. A purchase receipt goes in outside a bin; a bin move then puts it away. A warehouse with no bins works as before.
- Bin figures stay true: stock that leaves without naming a bin, such as a delivery without a pick list or an invoice that issues stock, takes only the stock that is outside the bins. To send goods that are in a bin, deliver them with a pick list or move them out of the bin first. A cancel or a reversal that would take goods still in a bin is refused in the same way.
- Pick lists: make a pick list for a sales order (each line with its bin and lot; the lot that expires sooner comes first, and an expired lot is never picked), cancel it, and read it. Making or confirming a pick moves no stock.
- Confirm a pick and deliver it: confirm what was picked, then deliver the order from the confirmed pick. The delivery takes the goods out of the picked bins, with their lots and serial numbers.
- Packing: pack the picked goods into packages, each with a barcode of its own if you give one, and read the packing slip.
- Barcodes and labels: scan barcodes when you confirm a pick or pack it, and get labels for the goods of a receipt or for an item.
- Documents: the pick list and the packing slip open as text, a web page or a PDF.

## 3.3.1 (2026-12-05)

### Fixed

- Bank lines from a bank feed now join the account's open draft statement, instead of making a statement of their own.
- The results card of online payments lists its payments, fees, refunds and payouts in the same order every time.
- A one-column CSV file can now be uploaded for moving in. An empty file is refused with "The file is empty."
- On a supplier bill, each value the books fill in now names the right line.
- The receive card always names its warehouse, also when every unit is rejected, and it warns about ordered units that have not arrived (rejected units count as arrived).
- An invoice that uses an expired lot, as its card showed, can now be approved.
- Serial numbers or lots cannot be switched on for an item that still has stock: move or count the stock out first.
- Cancelling a stock movement with no date takes today's date, and the card names it.
- Every way of submitting a supplier bill now updates its purchase order's status, so a fully billed order is closed.
- An unknown price list now offers your price lists, and a bank line moved to the statement's own account names that account.
- A change to a sales order names each line that leaves the order, and shows a kept line's quantity as old → new.
- A value the books refuse while reading your request, such as a reorder quantity of zero, is now answered with the refusal and what to fix, not with an error.
- An invoice, delivery or receipt of an item with serial numbers is no longer refused with "That card's amounts do not match its lines"; the card's serial row shows how many units it covers.
- An invoice of an item with serial numbers now issues the serial that its card showed.
- A supplier bill that had a supplier credit can now be paid.

## 3.3 (2026-12-04)

### Added

- Purchase orders: order goods or services from a supplier for delivery later; change an order's lines, dates and notes (the number stays, the revision grows); cancel an untouched order; close orders. Each order is a document you can open as text, a web page or a PDF and email to the supplier. You can record the supplier's confirmation, see the sent orders still unconfirmed, and list the open order lines with what is still due and what is late.
- Receiving against an order: receive the goods with rejected quantities kept out of stock, cancel a receipt that no bill or return names yet, read any receipt, and send goods back to the supplier against a receipt.
- Matching supplier bills: a bill's lines are matched to the order and the receipt, within the tolerances you set (quantity and price percents, and whether a bill needs an order and a receipt). A service bill can be attached to a service order. A discrepancy list shows the order lines whose received, billed, returned or credited quantities differ from the order.
- Supplier credits: record which items and how many units come off a bill; the amounts are worked out for you and applied to what you owe the supplier.
- Hold a supplier bill so payments skip it, and release it again.
- Four purchasing reports: open purchase orders, one order's status (ordered, received, billed and paid), each supplier's purchase history, and goods received but not yet billed.
- Warehouses: add a warehouse with its inventory account, rename it or make it the default, and list the warehouses with the value on hand. Move stock between warehouses at book cost, and ask another warehouse for goods with a store request.
- Barcodes on items (with a box code's unit), item categories such as Fasteners / Metric, and a catalog of the items you sell with their price and what is on hand.
- Lots, expiry dates and serial numbers: an item can track lots or serials and carry a shelf life; goods received, counts and write-offs take lots, serials, units and scans. You can trace a lot from receipt to sale, and see where one serial number is and every move it made.
- Stock counts: plan a count of a warehouse (the books' figures are frozen for it), then record the count sheet; the differences post at book cost.
- Stock views: stock on hand by item and warehouse with what is reserved, what is available and its value; each warehouse's stock value beside its inventory account; and the daily line names the lots that expire within thirty days or have expired.
- Reservations: reserve stock for a job or an order, and release it. Stock promised to others is never issued.
- Reorder levels: set when an item in a warehouse needs reordering and how much to order, see the items at or under their level, and a daily line names them. You can turn the proposals into purchase orders, one for each warehouse and preferred supplier.
- Landed cost: spread a freight charge over goods receipts; the share still on hand raises the stock value, and the share already sold stays in the freight expense account.
- Price lists: set rates on price lists, give a customer a price list, and list the rates. Orders and invoices for that customer take its rate when a line names none, and say which list it came from.
- Returns against a delivery: take delivered goods that are not invoiced yet back into stock.
- Moving in: bring your open sales orders from your old books.
- Online payments: set up Stripe and PayPal (the clearing, fees and chargebacks accounts) and test each key's permissions. Make a pay link for an open invoice (a Stripe card link, or a PayPal invoice); the link goes in the invoice mail and on the invoice, and any change to the invoice switches the link off. The books check Stripe for new payments, refunds, disputes and payouts, and PayPal for new payments, and one card posts them with their fees.
- Bank feeds: fetch your bank lines from a SimpleFIN Bridge account (at most four fetches a day), tie each provider account to a bank account of your books, and import the lines into a draft statement. Bank rules propose the entry for a kind of line, and an unmatched line can be posted as an expense, a transfer or a payment.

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
