# Changelog

What changed in ERPClaw for the people who keep their books with it, newest release first.

## 3.6.2 (2026-12-13)

### Fixed

- The full-screen chat refuses photos and PDFs before anything is sent. Send them from the chat page, where ERPClaw asks you first. The text of the message still goes. In 3.6 a photo or a PDF pasted or dragged into the full-screen chat went to the model's provider with no question; for a HEIC photo its file path went as text, and a photo of up to 2000 by 2000 pixels went with its Exif data (such as where it was taken).
- The notes of 3.6 now say what 3.6 does: a pay link whose payment was undone is counted in the daily line among the pay links that need your check.

## 3.6 (2026-12-13)

### Fixed

- A lost dispute on a card payment in another currency now posts at the rate the payment was booked at, with its dispute fee at the same rate. Before, it looked up the rate of the payment's day again, so once that day's rate was corrected, a chargeback of 1,000.00 GBP booked at 1.25 posted 1,270.00 USD at the new 1.27, not the 1,250.00 USD the payment put in. When you undid the card payment and recorded it again by hand, the chargeback takes the rate of the payment that stands.
- A customer statement to a past day now counts each invoice, payment, credit note, refund, write-off and discount that stood on that day, also one cancelled or undone later, so it agrees with the ledger and aged receivables for that day. Before, such a document left every statement: a credit note of 280.00 of 20 Oct, undone on 10 Nov, was missing from a statement to 31 Oct, which closed 280.00 too high. A document that stood when the statement opens and was undone inside its dates shows its undo as a row of its own, its number followed by "undone"; one made and undone inside the dates leaves the statement.
- The allocations.csv file of the books export no longer lists the invoices an undone payment was applied to, as if it still paid them; payments.csv still lists that payment, as cancelled. Before, an invoice of 500.00 that was paid, had its payment undone and was paid again showed 1,000.00 applied to it.
- The undo card of a journal entry in another currency, and its result, now show each figure in the entry's own currency with the books' figure after it, such as "800.00 EUR (868.00 USD)". Before, the card showed 800.00 USD for a line that posts 868.00 USD. What the undo posts was already right.
- A credit note that was undone now says so under its title, such as "Undone on 05 Nov 2026.", in the text, HTML and PDF of its document; its figures stay as they were. Before, nothing on the document said that it no longer counts.
- A refund that may repeat one already in the books now shows a "Possible repeat" line on its card, naming the other refund with its number and date. refund_customer's card names each refund of the same payment and amount that stands; the payments card and record_hand_paid_refund's card name one of the same payment and amount recorded by hand, since two refunds that Stripe reported are two refunds. Before, no card warned, so a part refund recorded by hand and the same refund later posted from Stripe's results counted twice. It is a warning only: the card still posts when you approve it.
- A pay link whose payment you undid stays paid, since the payment really happened at the provider and a reopened link could take it a second time, and it now says so. list_pay_links, the payments card, list_provider_results, the invoice document and the invoice's email card read "paid at the provider; its posting was undone on <date>", and the daily line counts it among the pay links that need your check, with the ways on: post it again with post_provider_results for the invoice (its fee stands and does not post again), refund it at the provider (a refund in full then posts nothing and closes, and a part refund waits until the payment is posted again), or close the link with close_provider_result and make a new one. Until you take one, make_pay_link makes no new link for the invoice. Before, the link read paid, with its address, while the invoice was owed again.
- reconcile_account no longer offers an undone entry, or the entry that undid it, as a match for a bank statement line, and explain_difference leaves them out too. Before, a statement line could be matched to an entry that had been undone.
- An undo refused because an account of the entry was merged or archived since, or because one of its tags is frozen, now says which: the account and the account it was merged into, with the day of the merge, or that it is archived, or the tag that is frozen. It also says the way on: an undo posts the exact mirror of the original lines, so record a journal entry by hand that reverses it on the accounts and tags in use now, or unfreeze the tag first and then undo.
- The chat's "Waiting for your OK (N)" now counts the cards that wait for your OK: those another person prepared that you may approve, and your own that you may approve yourself. Before, it counted the cards you prepared, so with two people the one who approves saw 0, and a card that waits for another person counted for the person who made it.
- The card an erpclaw run leaves on its page now stays open there for 24 hours instead of 10 minutes, and its page counts down from 24 hours; a card made in the web chat keeps its 10 minutes. It is still checked again before it saves: when what it read changes while it waits, such as the invoice it pays being paid by hand, a Yes posts nothing. While it waits, it counts in "Waiting for your OK (N)" like any card that waits.
- The full-screen chat now sets up its conversation with the books and answers. Before, it stopped at "Failed to set up session" and no question reached the model. A card it prepares waits in the Books inbox, where a Yes posts it and the chat goes on with the result.

## 3.5.1 (2026-12-12)

### Fixed

- A Stripe pay link in TWD, ISK, UGX or MGA made before the Stripe currency fix of 3.5 still asks Stripe for the old amount, such as 12.00 TWD for an invoice of 1,200 TWD. The payments card, list_pay_links, list_provider_results and the daily line now name each such link with the amount it asks for. The new close_pay_link, given the invoice or Stripe's id of the link, switches a Stripe pay link off at Stripe and in the books, so make_pay_link can then send a new link for the right amount. A payment Stripe still takes through a closed link waits on the payments card for your check and never posts by itself.
- A receipt photo you said yes to now goes to the model only while it answers that message, and only to the model the message was sent to. Before, after one yes the photo went again with every later message of the conversation, without a question, and to another model after you switched. Later requests now carry a line that says a photo was there, not the photo; to have it read again, add it to a new message, and the chat asks again. Outside the Mac app, the question's button now reads "Keep it on this computer".
- On Linux, a step of the system clock while a backup is being restored, such as a time sync or the machine waking, no longer makes the restore's staging database look left behind by a restore that stopped, so the cleanup of such databases no longer lists one that a restore still uses.
- Refusals that put something off to a later version now say why and, where there is a way, what to do instead, such as for removing a statement that holds lines from your bank feed (reconcile it as it is), merging a group account (merge each account under it, or change the parent group), a pay link from a provider that is not available (the provider to use), an opening stock balance for an item tracked by lot (receive it with its lots), a tool or setting the books do not offer, a plugin that is not first-party, a backup made at another core revision (the revision that restores it), and updating books whose plugin is missing.

## 3.5 (2026-12-12)

### Added

- Rename, renumber or archive an account, or move it under another group of the same kind, with change_account, and merge an account into another of the same kind and role with merge_accounts. A merge posts nothing: old entries keep the account they were posted to, reports, bank reconcile and the other reads count them on the account they were merged into, and new postings to the merged account are refused. list_account_history shows the changes made to an account. Accounts the books find by their number, such as 1200 and 4100, keep it and cannot be archived or merged away, and closing the year posts its own line to an archived or merged income or expense account.
- Revalue open receivables and payables in other currencies at a period's closing rate with revalue_open_balances. One card posts each customer's and supplier's difference to unrealized exchange gain or loss on the period's last day, reverses it on the next day, and locks the books through the run's date; a payment after the run counts its realized gain or loss once. Aged receivables and aged payables show a revaluation that still stands as a row of its own, so their totals match the ledger.
- A new exchange revaluation report lists each revaluation and its reversal on its own date, per customer or supplier, with the balance in its own currency, the rate the run used, the figure before and after, the unrealized gain or loss, and the net for the period.
- Record an expense from a receipt photo: attach a JPEG, PNG or PDF in the chat (a HEIC photo is refused with words). Before each message that would send the photo to the model to read the amount, the chat asks you, and "Keep it on this Mac" sends the text alone. The card shows the photo beside its rows in the chat, the Books inbox, the waiting page and the card's own page, marks an amount read from the photo "read from the photo: check it", and when you approve, the photo on the card is kept with the expense. The consent to use a hosted model now names photos, so your books ask for it once more for each hosted model they are used with, and a person who may not approve it is told that the card waits for a person who may.
- Switch off an app you do not use with switch_off_plugin. Its card counts the open work only that app can finish, with the tool that finishes each; it is refused while documents the app posted are in your books, or while an app that is on needs it, and nothing is deleted.
- See the messages your books sent with list_messages, newest first: who each went to, its subject, and whether it is waiting, was handed to the mail server, or was not sent and why. It never shows a message's text.
- The assistant can read which company your books are for with get_company_profile: its name, currency and books date, with its address, contact details and tax number.
- Undo a journal entry, an expense, a transfer, a credit note, a discount, a write-off or a refund with reverse_journal, reverse_expense, reverse_transfer, reverse_credit_note, reverse_discount, reverse_write_off and reverse_refund. Each posts the exact mirror, dated today unless you name a date, and keeps the original entries: an invoice owes the amount again, an undone refund gives its credit back to its payments, and a bank statement line matched to the entry goes back to unmatched, reopening a reconciled statement. An entry with a line moved to another account is refused until you undo the move, which reverse_journal does.
- Reverse a landed cost with reverse_landed_cost: the share it put into stock goes back to its bill's expense account. It is refused once goods it valued have been sold or issued. The bill can then be cancelled and recorded again, the new bill naming the cancelled one with corrects, and the receipt lines take a corrected landed cost. Cancelling a bill that a landed cost uses, or covering it with an order, now says to reverse the landed cost first.
- Ask for a deposit on an open quote with request_deposit: it is an invoice of its own, held in a liability account you name, and the quote stays open. Converting the quote takes each deposit that is not cancelled off the final invoice, with its tax, and the sales figures count the sale once, on the final invoice.
- Read profit and loss on a cash basis with get_report and basis cash: an invoice's or bill's income and costs count as it is paid, on each payment's date, and come off again when a payment is reversed. Credit notes, discounts, write-offs, supplier credits and exchange revaluations count nothing there, and the cost of goods sold counts on its own date. The other reports stay on the accrual basis.
- A new customer credits report lists, on a date, each payment a customer has not used yet, with a total per customer and in all; a refund lowers the credit from its date.
- A new sales tax report shows, per tax for a period, the sales, the tax collected, the tax on bills, what was paid to the tax office and what is owed, with what was owed before the period and at its end.
- Bring in your open purchase orders from your old books with import_movein_open_purchase_order, one card per order, before you sign the move off. Each becomes a purchase order that keeps its old number, and nothing posts. An order with anything received or billed before the move is refused, to enter by hand.
- Remove a draft bank statement imported by mistake with remove_statement, so its file can be imported again. Its lines and their matches go, and the postings they matched stay. A reconciled statement, or one that holds lines from a bank feed, cannot be removed.
- Record a card refund of an invoice paid by hand with record_hand_paid_refund: it comes off the payment you recorded, out of the account that payment went into. The payments check now also stages a refund of a card payment the books hold no result for, to record this way or to close with close_provider_result.
- Print labels for the bins of a warehouse with get_labels, for every active bin or only those you name. Each label prints the bin's barcode, else its code, and says when a code will not work in a pick or pack scan.
- While you are signed in to the books, the chat's title bar shows "Waiting for your OK (N)", the number of cards that wait for you; press it to open the Books inbox.

### Fixed

- Stripe amounts in TWD, ISK, UGX and MGA now follow Stripe's own scale both ways. Before, a pay link for 1,200 TWD asked Stripe for 12.00 TWD, and a Stripe payment of 1,200 TWD was booked as 120,000 TWD; ISK and UGX were off in the same way, and MGA by a factor of 100 the other way. An amount Stripe cannot take, or a currency Stripe gives no rule for, such as KWD, is now refused with words, never rounded or guessed.
- A Stripe fee taken in another currency than the sale's is no longer booked as if it were in the sale's currency: a 3.88 USD fee on a 100.00 EUR sale was booked as 3.88 EUR. A fee in your books' currency now posts as it is, and a fee in a third currency is held on the payments card with words, for you to record by hand and then close with close_provider_result, while the payment itself posts. The fee of a lost dispute follows the same rule.
- Cancelling a supplier bill with a line you moved to another account no longer takes the old account below zero while the new one keeps the amount: the cancel is refused until you reverse the move, and the refusal names its journal. Moving a line again after its earlier move was undone now moves it from the account it is back on.
- The stock on hand figure now adds a landed cost's share to an item's value. Before, it took the share off, so the figure showed less than the stock account.
- After a credit note on a taxed invoice is undone, the next credit note gives back the tax in full: the undone note's tax does not count. An invoice of 100.00 plus 10.00 tax, credited, undone and credited again, gives back 110.00, not 100.00.
- The customer statement leaves out a discount that was undone, so it closes at what the customer owes: an invoice of 500.00 whose 50.00 discount was undone closes at 500.00, not 450.00.
- A revaluation refuses a date in the future, since its run locks the books through that date and the books cannot be unlocked again.
- Stripe entries in TWD, ISK, UGX or MGA that your books posted before this update need a check, since an amount can be off by a factor of 100. Compare each payment, refund, fee, chargeback and payout with your Stripe account; where one differs, undo it (reverse_payment, reverse_refund, reverse_transfer for a payout, or a journal entry that reverses a fee or a chargeback) and record the right amount by hand. A Stripe result in one of these currencies that a check staged but did not post before this update never posts: the update closes it, and the payments card shows it with words until you check it in Stripe, record it by hand and close the row with close_provider_result. A pay link in one of those currencies made before this update still asks Stripe for the old amount, and while the books hold it, make_pay_link makes no new link for its invoice: switch it off in your Stripe dashboard and take that invoice's payment another way.
- One Stripe result that the books cannot take, such as an amount in a currency they do not keep, no longer stops the whole check: it is held with words on the payments card and in the daily line, until you record it by hand and close it with close_provider_result, and every other result of the check posts.
- A second part refund of one Stripe payment now posts: it waits on the card for the first, then posts on the next card.
- A Stripe payout in your books' currency now posts only once Stripe can no longer fail it, after the five business days that follow its arrival; until then the card says when it will post. A payout that Stripe shows as failed after it posted is reversed on the card, from the bank back to the clearing account.
- A staged card refund or chargeback of an invoice that is no longer open now says what closed it: each credit note, discount or write-off with its amount, beside each payment that stands on it with its amount, or that the invoice is cancelled, a draft or not in the books. Where only payments stand on the invoice, it says that its payment was recorded by hand, and a chargeback on two or more payments names their numbers. A lost dispute in another currency on an invoice paid by hand with one payment now posts at that payment's rate, and a refund still pending at one check is taken once it succeeds.
- A card's book line in another currency now shows the amount that posts in your books' currency, with the line's own amount and rate beside it, such as "credit 1,250.00 USD (1,000.00 GBP at 1.25)". Before, a payment of 1,000.00 GBP showed its receivable line as 1,000.00 USD while 1,250.00 USD posted.
- A card that waits for another person to approve it now stays open for 24 hours instead of 10 minutes, and every countdown shows the time it really has left. Your next message or card no longer replaces it.
- When another person approves a card that switches on or sets up an app, or you answer such a card on its page later, your chat gets the new tools the next time it uses your books.
- When you agree to use a hosted model in the middle of a request, the request now goes on in the same turn: a question is answered, and a change shows its card. You no longer have to ask again.
- A Yes on a card that gets no clear answer, for example while the books cannot be reached, no longer shows "Not saved. Try again." when it may have posted: the card says "Checking the result. Do not answer again." until it knows, and the Yes is never sent twice.
- After you sign in to the books, with the card's sign-in or with the Mac app's own sign-in, the card in your chat reads its state again: its buttons if it still waits, else what became of it, and the chat's input comes back. A sign-in never answers a card for you: you read it and answer again. Closing the sign-in leaves the card with a "Sign in to books" button, and inside the Mac app the card's sign-in line points to the button at the top of the window.
- In a short window, a card's No, Change something and Yes, go ahead buttons now stay in view: its rows scroll inside the card, with "More below" while more is hidden.
- A read in the chat now shows each figure once, in its text and one list, without labels such as "value" or "row".
- The first message of a new conversation, sent just after the chat starts, is no longer refused: it waits a few seconds for the books assistant, then goes to it.
- erpclaw run now ends normally after an answer. When the answer needs a card, the card waits on its page and the run prints its link.
- The set-up steps and the chat server's refusal to start without a password now name the password setting the chat program reads today; the older name still works.
- Books with no company set up now say that set_up_company is the only tool, instead of pointing to a command line.
- More cards now fill in a value you leave out, and say so, instead of refusing: goods received are still owed to the supplier, or paid when you name the account they were paid from; a new stock item takes moving average; a sales order is due on its order date; an email sender needs only its mail server and from address (port 587 with starttls unless you say otherwise). A tax payment reversal no longer needs a reason.
- When you name the account an expense or goods received were paid from with a word such as "cash", the card now says which account it took, for example "'cash' was read as 1110 Cash on Hand." On goods received, choosing one of the accounts offered for a word that fits more than one now works.
- A transfer to or from a cash account, such as Cash on Hand, now gets a card instead of being refused as not a bank or cash account, and the choices offered for a transfer account the books cannot find list cash accounts too.
- Mail that could not go out at once, because the mail server failed for a while or no sender was set up yet, is now sent again on its own while the books server runs, instead of waiting until you next approve a card.
- Reports now run with the purchases app switched off, the year closes with the sales app switched off, and an offer to switch an app on names the app that is off. With the stock app installed but switched off, closing the year is now refused until you switch it on, also when no stock items show, since its items cannot be read while it is off.
- An invoice number that fits no invoice, or a short number that fits more than one, now comes back with invoices to choose from: those that fit, else the ten newest, each with its number, customer and total. Asking for an invoice document also offers credit notes, and takes a short number that fits one.
- When email isn't set up, emailing an invoice, a quote or a purchase order, or sending a reminder, now says what fixes it: the mail app to switch on, saving the email sender (the owner only), or that no mail app is installed.
- add_barcode now refuses a code that a package already holds, naming the package, so one code never names both a package and an item or a bin.
- Cancelling a purchase receipt or a sales invoice now says on its card, as stock's own cancel cards do, that the goods leave or go back to the stock outside bins, where the warehouse's bins hold the item. Cancelling an invoice of a completed order now says that the order goes back to delivered.
- Moving a line of a landed cost or a sales return to another account is refused with a way that works: reverse the landed cost, or deliver the goods again against the order. Before, it said to post a journal entry, which a journal refuses for stock accounts.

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

- A change that would leave the bins of a warehouse holding more of an item than the warehouse has is now refused. Where the bins already held more before the change, only a change that makes that excess larger is refused, so such books keep working.
- A sales invoice refused because the goods are in a bin now says to move them out of the bin first.
- A count sheet line that names one bin now says when its plan counted the whole warehouse.
- Cancelling a stock movement or reversing goods received, in a warehouse whose bins hold the item, now says on its card that the goods go back to the stock outside bins, or leave it while the bins keep what they hold.
- Cancelling a supplier bill that has a supplier credit now says, when another supplier credit can take back more of the bill, to record one for its item lines. Cancelling or covering a bill that a landed cost used is now refused with the landed cost's number, and says that ERPClaw cannot undo a landed cost or correct the bill yet.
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
