# Changelog

What changed in ERPClaw for the people who keep their books with it, newest release first.

## 3.14.8 (2026-12-23)

### Added

- Goods you receive against a purchase order now come into stock at the order's price less the tax that is inside that price, at that tax's rate on the day they come. Ten units at 11.00 with a 10% tax in the price come in at 100.00, not 110.00. The receipt card says "10 accepted at 11.00, less 10.00 tax in the price (INCL10) = 100.00", and the receipt read shows "10.00 tax in the price left out" beside the value. This also holds for goods with serial numbers and for goods you receive in another unit than the order's. A landed cost goes onto the lower value: 20.00 on those goods makes their stock value 120.00.
- The bill for those goods claims the tax that was left out. A goods line on a bill that names no tax now takes the order's tax in the price by itself, and the card says "The price includes INCL10. The goods came in without it, so this bill claims 10.00." After goods and bill, Stock Received Not Billed and Purchase Price Variance both show 0.00, stock holds 100.00, and 10.00 stands as the tax of the bill. A bill with a tax taken from an order still asks for your Yes, also within your posting limit.
- A bill made before its goods came takes the same tax, and the goods then come in at the price less that tax: the same figures end the same way.
- The tax of the receipt's day decides what the goods leave out, and the tax of the bill's day decides what the bill claims. The rate on the day of the order decides nothing. Goods that came in on a day when the tax in their price was at 0% are the one exception (see the limit below). An order made when its tax was at 0%, with the rate 10% from 20 November, goods and bill on 25 November: the goods come in at 100.00, the bill claims 10.00, and Purchase Price Variance shows 0.00.
- When a bill claims another amount of tax than its goods left out, because the rate changed between the two days, the card names both amounts: "The price includes RED. The goods came in without 5.24 of tax, and this bill claims 10.00 by the rate of its day, so the 4.76 between them shows as a price difference." When one line takes goods of two receipts, the card adds up what both left out. The words "the goods came in without it" stay for the case where the two amounts are equal.
- A bill line that names no receipt now takes the oldest receipt with units that no bill has taken, counting the earlier lines of the same bill. An old receipt of 5 and a new one of 5, and one bill with two lines of 5: the first line takes the old receipt and the second the new one, which claims its 5.00 of tax. When no receipt has free units, the line takes none and bills those units as goods that are not in yet.
- When one bill line takes units of a receipt that holds the tax in its value and units of one that left it out, the card says "5 of these 10 came in with the tax in their value. Use two lines, one for each receipt."
- The receipt card for units that were billed before they came now says what comes in and where the difference goes. Billed without any tax: "These 10 were billed before without their tax (10.00). They come in at 100.00, and 10.00 goes to Purchase Price Variance as a cost. If the supplier's bill shows the tax, cancel that bill and record it again with the tax." If you cancel that bill and bill again with the tax, the books end at 0.00, 0.00 and stock 100.00. Billed with a lower tax: the card says how much less the tax was (4.76 in the example of 5% against 10%).
- When a bill names no tax for goods that came in without one, the card says where the tax goes: "The goods came in without the tax in their price (10.00). This bill does not claim it, so 10.00 goes to Purchase Price Variance as a cost." The same words show when you say the line has no tax.
- The cancel card of a bill that claimed a tax the order does not name now says so: "The goods came in at 100.00 because this bill claimed 10.00 of tax. If the next bill does not claim it, cancel the receipt and receive again before you bill." When a line is billed in two bills, each cancel card names only its own units. After the way out, stock holds 110.00 and the books end at 0.00 and 0.00.

### Changed

- A return to a supplier and a supplier credit work on the lower value. Ten units at 11.00 with a 10% tax in the price, received and billed, then 2 returned and 2 credited: stock holds 80.00, the tax of the bill stands at 8.00, and Stock Received Not Billed and Purchase Price Variance end at 0.00. With two taxes in one price, a walk of credit, return, new receipt and new bill ends at 0.00 and 0.00.
- Limit: when the Tax app is switched off, a goods line on a bill that names no tax, whose goods came in without the tax in their price, is refused: "PO-2026-00001 line 1 has the tax INCL10, and the Tax app is switched off. Switch the Tax app on, or say the line has no tax." Two ways on. If the order names the tax: switch the Tax app on and record the bill again, and it claims the tax; or say the line has no tax, and the bill is taken, with the tax left in Purchase Price Variance as a cost (the card says so, as above). If the order names no tax (the goods came in without the tax because an earlier bill claimed it, and that bill was cancelled): switching the Tax app on does not claim the tax. Either way the bill is taken with the tax (10.00 on 10 units at 11.00 with a 10% tax) in Purchase Price Variance as a cost, and stock holds 100.00. To avoid that cost, cancel the receipt and receive again before you bill.
- Limit: goods you receive while the Tax app is switched off come in at the full price, as before, and a receipt is never refused because of a tax. Their bill is taken with the same warning as before, which says the tax in the price is not filled in: stock holds 110.00 and Stock Received Not Billed, Purchase Price Variance and the tax of the bill show 0.00.
- In US books the goods still come in at the full price: 10 units at 11.00 hold 110.00 in stock.
- Books of the last release are updated with no row changed. A receipt made before this update keeps the full price in its value, and nothing is said to be left out. Limit: its bill does not take the tax by itself. The card names the tax and asks, as before, and a tax you then claim shows as a price difference of 10.00 on 10 units at 11.00 with a 10% tax. A receipt made after the update comes in without the tax, and its bill claims it.
- When all papers agree, Purchase Price Variance shows only cents of rounding, as a gain or as a loss. Seven units at 1.4285 with 10% in the price, received one by one and then billed, leave a gain of 0.01. Billed one by one and then received, they leave a loss of 0.01. In both, Stock Received Not Billed ends at 0.00 and the tax of the bill at 0.91.
- Limit: when a bill claimed a tax that the order does not name, made before the goods came (your matching settings allow this only when you say a stock line may bill with nothing received), the goods come in at the lower value. If you then cancel that bill and bill the goods again without the tax, that tax (10.00 on 10 units at 11.00 with a 10% tax) stays in Purchase Price Variance as a loss, and stock holds 100.00. The way out is on the cancel card of the first bill: cancel the receipt and receive again before you bill. The goods then come in at 110.00, and the books end at 0.00 and 0.00.
- Limit: when units are billed before they come with a rate for a tax in their price that goes up before the goods come, the goods come in at the lower value, and the difference between the two taxes stays in Purchase Price Variance as a cost. A tax at 0% on the bill and 10% when the goods come leaves 10.00 as a cost. The receipt card says so ("The tax in their price went up before they came, so they come in at 100.00, and the 10.00 between the two taxes goes to Purchase Price Variance as a cost."). Ask your accountant about that cost.
- Limit: goods you receive on a day when the tax in their price is at 0% come in at the full price, with nothing left out, even if the rate goes up before the bill. Their bill asks as before and does not take the tax by itself, and a tax you then claim shows as a price difference, which counts as a gain, while the stock keeps the tax in its value. A tax at 0% that becomes 10% on 20 November, 10 units at 11.00 received before and billed on 25 November: stock holds 110.00 and the bill takes no tax by itself. If nothing is billed yet, cancel the receipt and receive again on or after the day the rate starts: the goods then come in at 100.00 and the bill claims the tax.
- Limit: when goods came in at the full price because the order did not name the tax, a tax you claim on their bill is shown as a price difference, which counts as a gain, and the stock keeps the tax in its value. The card says so: "The order did not name this tax, so the goods came in at the full price. 10.00 shows as a price difference. If nothing is billed yet, cancel the receipt, put the tax on the order, and receive again." The same holds for a receipt made before this update. Otherwise ask your accountant about that price difference: a journal entry can correct its account, but it cannot change the value of your stock.

### Fixed

- The limit of 3.14.6 and 3.14.7 on a tax that is included in the price on a bill for goods from an order is fixed for goods that come in after this update. Before, your books claimed the tax and also showed the same amount as a price difference, and the goods stayed in stock at the price with the tax. Now the goods come in at the price without the tax, so a bill that claims it ends with no price difference: for ten units at 11.00 with a 10% tax in the price, stock holds 100.00 and Purchase Price Variance and Stock Received Not Billed show 0.00. This holds when the tax has a rate above 0% on the day the goods come, the rate is the same on the day of the goods and on the day of the bill, the order names the tax, and the Tax app is on: when you name the tax yourself, when the goods come before the bill and when the bill comes first. Goods that come in on a day when the tax in their price is at 0% are not fixed: see the limit above. When the rate changed between the goods and the bill, see the lines above about another amount of tax and about a rate that goes up.

## 3.14.7 (2026-12-23)

### Added

- You can now record a supplier credit against a bill that carries tax. The credit gives back its share of each tax of the bill line, in the price or on top, and the card shows each tax and the total credit. A tax on top is added to the credit's total.
- A credit keeps its own tax rows, so the tax report counts it, and when you credit a whole bill line, each tax account goes back to where it was before the bill. A credit on a bill that is paid stays open, and the next bill takes it.
- When the units received on a purchase order line (less returns) equal the units billed (less credits) and some amount is still held in Stock Received Not Billed, your books now move it to Purchase Price Variance. This happens after a receipt, a bill, a return, a credit, or the cancel of a bill or a receipt. The line then shows 0.00 in the received not billed report.
- The card says what it moves. Up to 5 of the smallest units of your currency (0.05 in dollars) shows as "Rounding on PO-2026-00001 line 1: 0.01 to Purchase Price Variance". More than that shows as "Rest of ... : 1.20 to Purchase Price Variance, because the bills cleared another amount than the goods received were worth".
- When you cancel the bill or the receipt, your books turn that amount back first, and the card says so. A cancel is refused at its card, with nothing saved, if its date is before that amount or if the Purchase Price Variance account was archived since.

### Changed

- A bill line for a purchase order now passes the price check when its rate is within your tolerance of the order line's price, or of its rate less its discount, or when its amount is exactly the amount the order gives for those units. A bill at the order's own price therefore passes at a tolerance of 0%. The refusal names the price the order has. A bill line is now checked against the order, not against the receipt, so a rate that was rounded from a receipt can be refused on a large quantity.
- Books of an earlier release are updated with no row changed. Nothing moves at the update. A line that was all billed and still holds 0.01 keeps it until the next event that leaves the line all billed again, such as a receipt with every unit rejected. A line that is finished keeps its 0.01 for now.
- In US books, the words on a bill for a purchase order now read each tax's own mark: in the price, or added on top. This holds also for a tax that was given its rate after the order. The card says there is nothing to add when the tax is in the price, and to add a second line when it was charged on top or, in books that bill only from orders, to put it in the order's price.
- For an older order, your books cannot tell, and say so, when any of its taxes came out at 0% on the order's day or is switched off now. The bill's amount does not change, and a bill from an order with no tax gets no tax words.
- With the Payroll import app, when every pay run is reversed, the cash-basis profit and loss is refused, by the entry's name, for a period that holds an entry that takes an amount off an account where a reversed run owed wages, or puts an amount on it with money into a bank or cash account. Your books cannot tell whether that entry paid the run. Wages booked by hand as a cost, an opening balance that adds to the account, an entry with its reversal in the period and an entry more than 92 days before the run's first pay date are not refused. To get the cash basis for wages again, book the wages by hand on another liability account, and pay them from that account.
- Limit: a receipt or a return that has to move a closing amount to Purchase Price Variance, or the cancel that turns one back, is refused at its card, with nothing saved, when a tag of the order line was frozen since. Unfreeze the tag, then record it.
- Limit: a purchase order line that is billed above the units received (inside your quantity tolerance, or with bills allowed before receipts) is not closed. Its rest stays in Stock Received Not Billed, and the received not billed report shows it, until the rest comes in or is credited.
- Limit: when you name a tax that is included in the price on a bill for goods from an order, your books claim the tax and also show the same amount as a price difference, which counts as a gain. The goods stay in stock at the price with the tax.
- Ask your accountant about that price difference. A journal entry can correct its account, but it cannot change the value of your stock.

### Fixed

- A supplier credit against a bill with tax is no longer refused. Before, it said that a credit on a taxed bill was not in ERPClaw yet.
- A credit against a bill with tax is still refused when the Tax app is switched off, and nothing is saved. Switch the Tax app on, then record it. A credit in another currency than your books' is still refused.
- An order line whose received and billed units are equal no longer keeps a cent of rounding in Stock Received Not Billed after part bills, returns, credits and cancels.
- In US books, a tax that is in the order's price and was given its rate after the order is now said to be in the price, and not to be added on a second line.

## 3.14.6 (2026-12-21)

### Added

- You can now name the bills that a supplier payment pays, by their number or by the number they had in your earlier books. The oldest of them is paid first; with no bill named, your oldest open bills are paid first, as before.
- If a number you give names two open bills, your books refuse it and give you a name for each. The one number of your opening balances still names all of them.
- With the Payroll import app, you can now link the journal entry that paid a pay run, such as the one made from your bank line, to that run. Linking posts nothing and moves no money.
- A pay run then shows what is paid and what is still open. You can take a link back, which needs the right to reverse.
- While a pay run has a linked entry, you cannot reverse that run. While the Payroll import app is on, you also cannot undo the linked entry or move one of its lines to another account until you take the link back.
- Cash-basis profit and loss is still refused while your books hold a pay run that is not reversed.

### Changed

- When a supplier payment would settle more bills than its card can show, your books now say how many fit, which ones, how much to pay first and how much is then left. That answer saves nothing.
- A customer's payment over too many invoices for one card now says how many fit, which ones and how much. A refund that takes credit from too many payments says how much to refund first.
- The supplier payment card now shows a bill's number from your earlier books.
- When very many bills are on hold, the supplier payment card gives their count and sum instead of one line each.
- When very many earlier payments look like a customer's payment, its card says so in one warning.
- When the payments stored against a bill are more than one payment can check, your books name the bill and say why.
- Build the chat program again with this update, in the order that the README gives under "Back up and update". Until you do, your chat still follows redirects.
- For people who write apps: your app may now import card_has_room from erpclaw_core.contracts.
- Outside US books, a bill line for a purchase order now takes that order line's taxes added on top of the price, fixed taxes and 0% taxes when you name none. The card shows them and asks for your Yes, also within your posting limit.
- For goods, when one of the order line's taxes is included in the price, none of them is filled in: the card names them and asks you. A service line takes all of its order line's taxes.
- Limit: when you name a tax that is included in the price on a bill for goods from an order, your books claim the tax and also show the same amount as a price difference, which counts as a gain. The goods stay in stock at the price with the tax.
- Ask your accountant about that price difference. A journal entry can correct its account, but it cannot change the value of your stock.
- In US books, the order's tax is not put on the bill, and the card says what to do. If the supplier charged a tax on top of the price, add a second line to the same bill: an expense account with the tax as its amount.

### Fixed

- Paying a supplier is no longer refused because you have more than 200 open supplier bills and items.
- When the server at your model's address sends a request to your model on to another address (a redirect), the chat no longer follows it, on the same server or another. Before, your words, your figures and often your key could go to an address that you never saw.
- The chat then sends nothing more and tells you to put the right address in your chat settings.
- When one app's daily check fails, you still get the daily line for your other apps, and it says which app's check failed. That app is checked again the next day.
- A daily line that only reports a failed check offers no Prepare button.
- When a fault in one app stops its card, Prepare still makes the other cards and tells you that not all were made.
- Changing a purchase order, even only its date or a note, no longer drops its tax from the total. Each line keeps its taxes unless you name others or say it has none, and the card shows the old and new tax.
- If an earlier change took the tax off an order that is still open, change it and name the tax on each of those lines to put it back.
- If your books cannot tell which tax an older order has, they ask you to name it before they change an amount. A bill from that order warns you and adds no tax.
- Changing the lines of a repeating invoice no longer drops their tax: an item already on it keeps its taxes unless you name others or say it has none. If the item is on lines with different taxes, you are asked which.
- If an earlier change took the tax off a repeating invoice, change its lines and name the tax, and check the invoices it has made since.
- An older repeating invoice may hold a tax by a name that no tax in use has now. Unless the customer is tax exempt, its invoices are then not made until you name the taxes for its lines, and your books say so.
- Such a repeating invoice is never billed with another tax. The list of repeating invoices shows no total for it and says why.
- A fixed tax per unit on a bill line for a purchase order now counts each unit, not one.

## 3.14.5 (2026-12-21)

### Changed

- Your yes to a hosted model now holds only for the address that its card shows: the name of the server that gets your data, with its port number, such as `api.anthropic.com:443` (a `muse` card shows the name alone). If your data would go to another server or port, your books ask again; a `muse` model is refused instead.
- After this update, your books ask once more for each hosted model you approved before, except a `muse` model.
- A `muse` model now works with your books only at its own address, `api.meta.ai` on port 443.
- A model that the chat program reaches through an add-on (an AI SDK package) no longer works with your books: your books say they cannot read your model's address. Step 7 of the README says what to do.
- Build the chat program again together with this update, in the order that the README gives under "Back up and update". With an older one, your books refuse every model that needs your consent.
- The card of a new till now also says when the till has no default taxes.
- Online shop: after a daily read, the daily line says when the shop refuses the key or no key is set, since when and what to do.
- When the shop limits the calls, does not answer or gives no usable answer, the daily line says so after three daily runs in a row.

### Fixed

- A counter sale and a project time bill no longer ignore a blank tax name. They refuse it, and so do a till's default taxes, a supplier bill and a purchase order.
- A card that was already waiting with such a blank name now ends with the refusal when you approve it, and nothing is saved.
- A bill that an earlier version kept as a draft with a blank tax name can still be submitted, without that tax. Check the tax on such drafts and on entries made before, and the default taxes of your tills.
- What you owe suppliers is no longer refused above 200 supplier bills and items. It is stated for all of them, for all suppliers or for one.
- When that answer leaves suppliers out, it now says to ask for aged payables as of its date.
- Online shop: an order that cannot be read, but whose number can, no longer stops the other orders. The books set it aside, do not post it and tell you.
- The books ask the shop for such an order again. If you record it by hand, close it by its number with close_shop_row, kind order.
- An order that you post or close while a read sets it aside stays posted or closed.
- A very long reason for holding a shop refund is now shortened, and still says what to do.
- An update or a restore of older books no longer fails because of the name of an added app that depends on Tax. Each app's changes now run after those of the apps whose records they read.

## 3.14.4 (2026-12-21)

### Changed

- With only the Email to a folder app on, in books of your own, the card that emails an invoice, a quote or a purchase order now says before your Yes that the mail will not be sent, why, and what to do. The answer after your Yes says that it is not sent.
- A mail approved that way, also one still waiting from before, is never sent later. To send it, switch off the Email to a folder app, switch on the Email app and set up its sender, then email it again with a new card.
- In books of your own, a purchase order is no longer marked sent by such a mail, and a payment reminder that cannot go out is refused before the card, with nothing recorded.
- With only the Email to a folder app on, in books of your own, the cards that create or change a recurring invoice set to submit and email, and the card that makes its due invoices, now say that no email goes out, and the answer after a run says that no mail went out.
- Earlier versions marked a purchase order sent, or recorded a reminder as sent, for such a mail, and these may still read as sent. Look at the message list to see which mails were not sent.
- A reminder step recorded as sent in that way is not offered again, so the customer may never get it.
- Online shop: a refund that the shop does not give readably, or refuses by itself, no longer stops the reading of other refunds and new orders. The books set it aside and tell you until it is read or closed, or the shop no longer has it.
- Refunds not tried yet are still read first, so while they wait, a read, also the daily one, brings no orders. Pages of orders left over are read before an unread refund is asked again.
- The daily run asks for an unread refund again after a week, and at least three days after the last retry. When you ask with fetch_shop_orders, retries take turns with new orders.
- A refused sign-in, a limit on calls or a shop that cannot be reached still refuses the whole read, except on a retry of one unread refund. When you ask, that read names the refund and says why, and the next one reads orders.
- An order is now held while a refund the shop listed for it is not read. It goes back to waiting once the refund is read or the shop no longer has it.
- If you record such a refund by hand, close it by its number with close_shop_row, kind refund. Its order, if not posted, then stays held for you to record by hand and close.
- Daily work now also counts the shop refunds that wait to be read.
- You can now ask list_assets for only the assets you sold or scrapped. The list of all assets already showed them.
- The card that adds a new version of an outside app, when the app is on and still needs a host of yours, now says to switch it off and on again to name the host.
- Selling an asset against an invoice line now counts only what is left of that line after credit notes, also those of till returns and shop refunds, and after discounts. On an invoice with several income lines, a discount comes off the counted line.
- If an earlier disposal counted money you had given back, reverse it and dispose of the asset again.
- While a disposal that counts an invoice line stands, a credit note or till return that takes back the counted line, and any discount on that invoice, are now refused, and such a shop refund is held. Each says what to do. Where the income of several items on an invoice is booked as one amount, the books cannot tell them apart, so a credit note for any of them is refused too.
- For people who write apps: ERPClaw's own pay-link app can now call a read service it declares while it fills a link in a preview, a read or a document. Another publisher's pay-link app still can only inside an approved card's commit, and none can call a write service.
- For people who write apps: your app may now import json_holds_value from erpclaw_core.dialect.

### Fixed

- A new journal file of the Ledger file link app no longer uses a document number that an earlier file used. Files already written keep their numbers.
- get_ledger_batch shows the numbers that the batch's file holds, or says that they could not be checked against the file.
- When a batch is refused because today has no open accounting period, the refusal now says so and what to do.
- Quality: inspection and non-conformance cards now say when all the goods of a purchase receipt line went back and are no longer on hand.
- The list of a document's files no longer says that a file was sent with a mail that failed.
- A recurring invoice kept as a draft no longer says that it is emailed.
- When ERPClaw shows older stored text, more ways of writing a secret are now withheld whole, such as a quoted value with more joined to it or a value that starts on a later line. Some harmless lines written in those ways are withheld too.
- For people who write apps: an input named title is no longer dropped from a tool's form.
- An older backup with finished work orders now restores instead of being refused.
- When an added app is left out because its files failed their check, the refusal to back up such books now names the app, what failed and what to do.
- With very many payments, invoices, bills or orders in the books, some reports and lists could fail. Aged receivables, customer credits, income by customer, the sales figures, payment reminders and what is paid and still owed on an invoice no longer fail for that reason, and their figures are unchanged.
- The same is true of aged payables, cash-basis profit and loss, supplier purchase history, the bill and goods receipt lists, reorder proposals and the open sales order lines used for planning. What you owe suppliers is still refused when there are more than 200 supplier bills and items; ask for aged payables.
- A blank tax name on a sales invoice, a repeating invoice or a deposit request is now refused instead of being billed without the tax. A counter sale and a project time bill still ignore a blank name, so check the tax on them.

## 3.14.3 (2026-12-21)

### Added

- You can now bill a delivered sales order in the chat by its number, with its sales tax. Name the tax, and give an item its own taxes where it differs.

### Changed

- In books with a sales tax, the card of an order's invoice that names no tax now says that it adds none, unless the customer is tax exempt. It always asks you, also within your posting limit.
- When a sales order has delivered goods that are not invoiced yet, a new invoice by item, a converted quote, a submitted draft or repeating invoices for the same customer can take those goods out of stock again. The card now warns you, names the order and asks you, also within your posting limit.
- Counter sales, service visit bills and shop orders do not give this warning.
- An added app made outside ERPClaw whose files fail their check when ERPClaw starts no longer stops ERPClaw. The app is left out and never loaded.
- Books that record such an app do not open, update or restore, and the message names the app, the reason and what to do next. An app whose own code fails while it loads still stops the start.
- Some harmless text that names a password or an authorization is now withheld whole.

### Fixed

- When the books show older stored text, they now withhold secrets written in more ways: in three quotes, as a quoted sign-in scheme with its value, or going on below its line. Before, a part of such a secret could still show.
- A list nested very deep is now withheld or refused by the key check. Before, the answer could end in an error.
- When the books hold back their answer about a card because it holds a key, the answer now still says whether the change was saved, declined or refused. Before, it did not, and the assistant could prepare a saved change again.
- Code of an app can no longer use the server's own functions that save, check or remove the stored mail password or a model key. Clearing the mail password on the email settings card works as before.
- A copy of your books that an app check made is now removed also when the check is told to stop.
- An approved app's folder is now written whole or not at all.
- The assistant no longer offers to add an app that your books already approve.
- For a new version of an app, the add card now shows the server address your books already record for it, instead of saying that you still name one.
- Restoring an older backup now fills in computed values oldest change first, as the update does. No real books were affected, since no such step exists yet.
- While the sale or scrap of an asset stands, you can no longer move a line that it counts to another account, nor undo a move of such a line. Reverse the disposal first.
- A sale or scrap that meets a line already moved to another account is now refused, or takes the cost off the account that counts it now. The refusal names what to do, and one cost is not taken off twice.
- The asset register and the check on a new asset's cost now count an account together with the accounts merged into it.

## 3.14.2 (2026-12-21)

### Changed

- The asset register now says when an asset's cost is not in the books on the date of the register, because it is posted later or was reversed.
- The card for selling an asset now names the document, line and account of a posted credit that it counts as the money from the sale.
- A return receipt at the till for a sale with a discount now says that the discount is already off the amounts.
- Limit: the money from the sale of an asset is either an amount received into an account at that moment, or an income credit already posted from a sales invoice or a journal entry.
- A receipt that you booked from a bank line cannot be counted as that money: it is booked as a customer's payment or a transfer, and neither is income. If you made a sales invoice for the sale, count its income line.

### Fixed

- An asset can no longer be sold or scrapped on a date before its cost is in the books, nor when its cost has been reversed. The refusal says what to do next.
- While the sale or scrap of an asset stands, you can no longer cancel an invoice or undo a journal entry counted as the money from that sale, nor undo the journal entry that is the asset's cost. Reverse the disposal first.
- The daily line on budgets now counts a spend once, also when it goes over several budgets or months.

## 3.14.0 (2026-12-20)

### Added

- Books in one SQLite file, for one person on one computer, beside PostgreSQL, which stays the main kind. You need a local disk and SQLite 3.35.0 or newer, and no database server. To start, point ERPCLAW_DATABASE_URL, ERPCLAW_MIGRATION_URL and ERPCLAW_OWNER_DATABASE_URL at one sqlite:/// file, run erpclaw-books-create once and start the books server. To update, stop the server and run erpclaw-books-update: it makes a dated backup beside the file first and keeps the old file as books.db.prev. To copy the books safely by hand, stop the server, then copy the whole folder. The README section "Or: one file for the books (SQLite)" has the commands.
- Limits of the SQLite edition. SQLite books have fewer guards in the database than PostgreSQL books. The database triggers, functions and the limited server role are not there, so the database does not refuse: changing or removing posted and other recorded rows, or emptying their tables; changing what a record such as a warehouse, bin, work order or pick belongs to; a line put into anything but a draft invoice, draft bill or open quote; a bill line removed from a bill that is not a draft; a status moving back, or a fixed field of a submitted document changing; a submitted sales order's total, discount, delivery date or ship-to address changing without a new revision before delivery; a changed order, item, warehouse, currency or line number on a purchase order line; a changed amount or account that was set on a work order, its operations, a warehouse or a pick line; wrong amounts of a payable, a receivable or an allocation, such as a supplier credit allocated in another currency; a ledger line on a receivable or payable account from the wrong document; editing or removing the tax lines of a posted document; a stock item becoming a service, a bill of materials with another company's warehouse, or a change to a ready company's name, currency, fiscal year start, date order or time zone, or to the books' identity; consents and sessions moving back; a person grant beyond what a card may give; removing a stored file before its retention date (and the database writes no audit line for a removal); changes to the database's structure; edits to the audit trail or the approval records; a value of the wrong type or a text too long for its field. Table checks, unique rules and links between rows are there. ERPClaw's own checks still run, but they do not repeat each of these in the database's place.
- Also: one person owns and approves, with no second person, no roles and no database login, so anyone who can read the file can read the books. One company in a file. No books over a network or in memory. One writer at a time. No old upgrade step, and no restore of an older backup into file books. No outside apps. A failed provider fetch is not counted against the day's calls. The whole test suite has not passed on file books, so a feature that no test there covers is unproven on them.

## 3.13.6 (2026-12-20)

### Fixed

- The cash basis is now refused while the books hold an imported pay run that is not reversed, whatever the period, and for a period that holds a pay run or its reversal, since it cannot show the wages of a pay run. Use the accrual basis.
- A disposal of a fixed asset is now held back by every earlier disposal of the same cost, also one of an asset removed since. Where such a disposal was reversed on a later date, a disposal dated before that date is refused, so the cost is not taken off twice.
- The key check now catches longer Google and xAI keys, in the books and in the chat.
- The feedback file now also masks a second named password that starts inside the quoted value of a first one.

## 3.13 (2026-12-20)

### Added

- Sell over the counter with the Point of sale app, which a card switches on; it needs the Sales app. set_up_till names the till's warehouse, its walk-in customer, its cash account, a card account if you take cards, default taxes, the step cash rounds to (0.05, 0.10, 0.25, 0.50 or 1.00) and the accounts for the rounding difference and for a count over or short. list_tills reads the tills, and change_till changes one while no session is open on it. open_till_session opens a session with a counted float, and a till has one open session at a time. Setting up, changing and opening post nothing.
- At the open till, record_counter_sale sells through the Sales app: an invoice for what was sold, the cash or card you took as its customer payment, cash rounded to the till's step with the difference posted, and the goods issued from the till's warehouse. It is a routine entry, so within your posting limit it posts with no card. A card payment is recorded in the account you named. A line with a quantity or rate the invoice tool would refuse gets no card. list_counter_sales and get_counter_sale read the sales and what came back; get_counter_receipt prints the receipt. return_counter_sale takes goods back through a Sales credit note and refunds the cash or card payment, on the day of the sale while its session is still open. A return over what is left of that payment is refused, naming what was paid and what is left. For a closed session the answer points to create_credit_note and refund_customer. close_till_session takes your drawer count, posts the difference from the cash expected and shows the session's figures; with the Reports app, pos_session_report reads them later, without a date range.
- Bring an online shop's orders into the books with the Online shop app, which a card switches on; it works with a WooCommerce shop and records through the Sales app. The switch-on card names the shop's host and says the app's key is sent to it; a different host is refused. set_up_shop names the books customer for the shop's orders, the clearing account the shop's payments land in, the shipping income account, the shop's tax labels matched to your taxes, and the first order date. The clearing account must be a payment provider clearing account that your books' online payments do not already use. The books read the shop once a day, and you can ask with fetch_shop_orders; together that is at most four requests a day. One read takes either a page of new or changed orders or one waiting refund, so while refunds wait, a read, also the daily one, brings no orders. Reading posts nothing.
- post_shop_orders posts one shop order on each card: a Sales invoice at the shop's amounts, the customer's payment into the clearing account and the stock issue. An order does not post twice. A card made before the books read a change to its order does not post. Approving does not ask the shop again, so an order cancelled or changed at the shop since the last read posts as it was read: run fetch_shop_orders before you approve (while refunds wait, it reads those first). A later cancel or edit of a posted order is not taken in; a later refund is still read. Do not record it by hand unless you close its row. An order whose payment the shop has not confirmed waits. An order is held with its reason when it was cancelled, an item is unknown, stock is short, the total is a cent off, or no unit price keeps the shop's total exactly. post_shop_refunds posts one refund on each card, as a Sales credit note with the refund of the order's payment. It holds a refund whose order is not posted or was closed by hand, that brought back no goods, whose order had shipping (also a refund of goods only), or whose clearing account is no longer the one named. If the shop answers that it no longer has a refund it listed, the books stop asking for it; after another error they read it again later. list_shop_orders shows the latest 50 rows of what was read, daily work counts the orders that wait or are held, and close_shop_row marks one as recorded by hand. Limits: the app posts no payouts, no shop fees and no refund of an order with shipping, and the shop's money stays in the clearing account until you move it yourself.
- Keep monthly expense budgets with the Budgets app, which a card switches on. set_budget saves twelve monthly amounts, or a year's amount split over the months, for an expense account and a fiscal year, for one tag if you choose, set to warn or to stop; an account, year and tag have one live budget. change_budget changes one, archive_budget keeps its number and amounts, and list_budgets reads them. With the Reports app, the budget_against_actual report compares them with what was spent, by month and for the year. The cards for bills, expenses, journals, expenses booked from a bank line, recategorizing and the payment provider's fees and chargebacks show what is left.
- Under a warn budget, spending that goes over asks for your card even within the posting limit, is kept in list_budget_warnings and is counted in daily work. Under a stop budget it is refused at the card or at approval and nothing is saved; a supplier's credit and a cancel still work. Pay runs, depreciation and the sale or scrap of an asset only warn, even under a stop budget. Limits: budgets check only the spending named here (bills, expenses, journals, expenses booked from a bank line, recategorizing, and the provider's fees and chargebacks) and, to warn, pay runs, depreciation and asset disposals. No other posting is checked, for example cost of goods, stock moves, write-offs, the parts of a service visit, till count differences and cash rounding, currency revaluation, exchange differences on supplier payments and customer discounts. And while the Reports app is off, spending that a budget covers waits.
- Read how the apps work in the app pages that come with ERPClaw, in docs/apps/, each saying what the app is for, a typical day, what you ask, what the card shows, what it needs and its limits. Among the apps new in 3.11 to 3.13, only Projects and time has a page: Point of sale, Online shop, Budgets, Fixed assets, Ledger file link, Payroll import, CRM, Quality and Maintenance have none.

## 3.12 (2026-12-20)

### Added

- Keep project work in the books with the Projects and time app, which a card switches on. add_project makes a project and its own tag in the same card; change_project and close_project change and close it, and a closed project takes no new time. add_task, record_time, list_time and cancel_time hold the work: record_time logs a task's hours at the project's rates, at most 24 hours a record and not for a future day, and a record has no person or pay field. Tag a bill line with the project and it shows in the project's costs. bill_project_time posts a Sales invoice with one line for each task and rate, tagged with the project; it is refused when the Sales app is off, when nothing is ready to bill, when the project has no customer or when its income account cannot be used. list_project_billings reads the billings. With the Reports app, the project_job_cost report shows the project's tagged income and costs, its hours, and the time cost that was not posted. Apart from that invoice, the app posts nothing.
- Keep a fixed asset register with the Fixed assets app, which a card switches on. add_asset_category, change_asset_category and list_asset_categories set the accounts and the depreciation method, straight line or declining balance, with a life in months. add_asset registers an asset at a cost your books already hold — a bill line marked as an asset, a journal line or an opening balance — and posts nothing; the same cost cannot be taken twice. change_asset, remove_asset, list_assets and get_asset work with the register. make_depreciation_schedule lays out the monthly amounts, down to the value left at the end that you name, and posts nothing; post_depreciation posts the months due up to a date, and a month posts once. reverse_depreciation takes a posted month back, a locked period refuses the card, list_depreciation reads the lines, daily work says how many are due and the year-end checklist flags those not posted.
- dispose_asset sells or scraps an asset: it posts the depreciation up to that date, takes its cost and accumulated depreciation off the books and books the gain or loss. The sale money is an amount received into an account at that moment, or an income credit already posted from a sales invoice or journal line, counted once. A sale or scrap dated before months already posted is refused, no depreciation posts after it, and reverse_asset_disposal puts the asset back. With the Reports app, the asset_register and asset_forecast reports show the register and the depreciation to come. In the cash-basis profit and loss, the gain on a sale counts on the date of the sale.
- Write your books' postings into a journal file for QuickBooks Online with the Ledger file link app, which a card switches on; you import the file there yourself. map_ledger_accounts matches each books account to an account name in QuickBooks Online — one match to an account, and a match once made cannot change; list_ledger_account_map reads them. make_ledger_batch writes the postings not yet in a file, up to a date you name. An account with no match is refused by name, and each posting goes into one batch only. The postings that close the year are left out, and opening balances too unless you ask for them; the answer counts what was left out. confirm_ledger_batch records your import, and a new batch waits until the last one is confirmed. export_ledger_batch_again writes the same file once more after a failed import; its card warns that importing it after the first one worked counts each line twice. Writing a file needs the export right. list_ledger_batches and get_ledger_batch read the batches.
- Bring a payroll provider's totals into the books with the Payroll import app, which a card switches on. set_payroll_map matches the provider's payroll codes to books accounts, and the first map names the provider as the system of record. At most one code may be marked as net pay, and it must be a liability account. A later change adds a version, and list_payroll_map reads them. import_pay_run posts one balanced voucher from a CSV file or typed lines, the amounts summed for each account and side. A code with no match, a run that does not balance and an amount that would need rounding are refused, and the card names the net pay account when one is marked. reverse_pay_run posts the exact mirror of a run once and needs the reverse right; a run imports once, and its run id stays taken after a reversal, so a corrected run imports only under a new run id. list_pay_runs and get_pay_run read them. The app runs no payroll and holds no person, rate or tax: it posts the provider's totals. Limit: the cash basis cannot show the wages of a pay run. It is refused for books with an imported pay run that is not reversed, whatever the period, and for a period that holds a pay run or its reversal. Use the accrual basis.
- For people who write apps: an app's tool can make its own tag kind and tag value inside the app's approved card, with the core's make_dimension_value. A call outside an approved card is refused, and a call the core refuses leaves no tag rows behind.

### Changed

- A pick list leaves quarantine bins out. The card names the bin and the quantity left out in it, and a quarantine bin named on a pick line is refused. Confirming a list whose bin has since become a quarantine bin is refused, and the list stays open. A short pick says how many more sit in quarantine bins when those goods alone would fill the gap. Limit: the free stock figure still counts the goods in quarantine as free.

## 3.11 (2026-12-20)

### Added

- The CRM app, which a card switches on. Keep leads with add_lead (a name, a mail address, a phone, a city and a note; a blank name or a malformed mail address is refused), read them with get_lead and list_leads, and close one as lost with close_lead. convert_lead turns an open lead into a customer by a card: the card warns when a customer of a near name is already in the books, and a customer with exactly the same name is refused. Keep contacts, for a lead or a customer, with add_contact, list_contacts and get_contact. Keep opportunities, with an expected amount and a stage, with add_opportunity, read or move them with get_opportunity and change_opportunity_stage, and list them with list_opportunities, which shows the total of the open ones it matches. Record an activity — a call, a meeting, a mail or a task with a due date — on a lead, opportunity or contact with record_activity, and read or finish them with list_activities and complete_activity. make_estimate_for_opportunity makes a Sales estimate for an open opportunity of a customer; with the Sales quotes app off, the answer offers to switch it on instead. CRM posts nothing and moves no stock.
- The Quality app, which a card switches on. save_inspection_template saves an item's ordered checks, and list_inspection_templates lists them, newest first. record_inspection marks each check line pass or fail and pins the inspection to one purchase or stock receipt line, lot, serial or finished lot of a work order; list_inspections and get_inspection read them, also after the app that made that record is switched off. For a purchase receipt, get_inspection shows the received, rejected and accepted figures. record_verdict gives the verdict by a card: accepting ends the inspection, and rejecting needs a note and offers next steps in other apps, such as a return to the supplier or a move to a quarantine bin, without posting or moving anything itself. The verdict card of a rejected purchase receipt says "Rejected on arrival" with its reason and the rejected quantity. attach_certificate attaches your certificate files to an inspection; the card names them, and approval is refused if a held file changed. list_certificates lists them and remove_certificate takes one off.
- Also in Quality: raise_non_conformance records a complaint or a fault, pinned to an inspection or to a purchase receipt, stock receipt, work order or delivery; a second open record on the same pin is refused. get_non_conformance and list_non_conformances read them. resolve_non_conformance closes one, and is refused while an action is still open; cancel_non_conformance freezes the record. plan_action plans a corrective or preventive action with its steps, complete_resolution completes a step, and list_actions and get_action read them. Two reports, for inspections with no verdict yet and for open non-conformances and their actions, answer for today only. Quality keeps records: its cards post nothing and move no stock.
- The Maintenance app, which a card switches on. add_equipment, list_equipment and change_equipment keep a customer's machines, with item and serial number if known; an active item and serial sit on one equipment record. record_maintenance_request makes a numbered ticket, list_maintenance_requests lists them and close_maintenance_request closes or cancels one; a closed request cannot be changed or take a visit. add_preventive_schedule saves a title, an interval in whole days and the next due date, and list_preventive_schedules and change_preventive_schedule read and change schedules. record_service_visit records the work, its minutes and the parts used, by equipment or request; a visit cannot be dated in the future and its minutes are whole. A visit on a schedule sets the next due date to the visit date plus the interval. list_service_visits and get_service_visit read visits. Recording a visit posts nothing and moves no stock, and a visit holds no person and no pay field.
- To charge for a visit, bill_service_visit bills it through the Sales app, and the visit keeps the invoice number; the bill card shows the tax, the total, the parts' cost, the warehouse and the lot or serial each part comes from, and each line's department. For warranty work, issue_service_visit_parts takes the parts out of stock at no charge to the customer and posts their cost to Cost of Goods Sold against Inventory, as the card shows; that posting cannot be recategorized. cancel_service_visit cancels a visit, puts warranty parts back and reverses that posting, which needs the reverse right; it puts a schedule's old due date back while the visit is still the schedule's latest, and a billed visit can be cancelled after its invoice is cancelled in Sales. The cash-basis profit and loss counts a warranty part's cost on the day it was issued and its return on the day it came back.
- The equipment, request and schedule cards post nothing. The card that switches Maintenance off counts open requests, unbilled visits, warranty issues and active schedules, and is refused when that work changed since the card was made. One report lists open service requests and due preventive schedules up to a date you name.
- Manufacturing can plan what to make and what to buy. set_planning_settings sets how many days of open sales orders to count, 90 as books start, and how many days to allow for each level of making. list_planned_work_orders reads your open sales lines, your stock on hand, your open work orders and the newest bills of materials, level by level, and answers what to make: each shortage with its item, warehouse, quantity, bill revision and the date it is needed. What a draft, released or open work order still has to make counts as supply, and the components it still needs count as demand. The components to buy show in list_reorder_proposals. Goods in quarantine bins do not count as available. A sales line whose item has no bill of materials gives no component demand, and a bill that loops into itself is stopped and counted. create_planned_work_orders makes one draft work order for each planned row and posts nothing; when stock and open orders already cover the sales, it says so and plans nothing.
- Log actual time on a work order's operations. In mfg_bom_save an operation can be marked actual; a planned operation keeps its frozen minutes and rate. record_time_log logs the minutes run and the good units of one operation of a released work order, at the hour rate frozen when the order was released; you cannot log more good units than the order has left. list_time_logs reads the logs with each operation's totals. Logging posts nothing. Each completion takes its share of the logged cost into the value of the finished goods, credited to the work center's expense account, and the last share takes the remaining cents. Cost logged after the last completion, or left on an order closed short, stays in the work center's account, and the traveler says so. Cancelling the order reverses the shares its completions took and keeps the logs. A log holds no person and no pay, and there is still no work-in-progress account. The traveler shows each operation's planned, logged and absorbed cost, as many as fit, and the open work orders report shows each order's totals. A completion keeps the finished lot or serial numbers, also for orders completed before the change.

### Changed

- list_reorder_proposals also counts the component demand that manufacturing planning finds, and suggests the greater of the reorder rule and the shortfall, rounded up to the pack multiple. An item with demand and no reorder level is listed with a line that says so, and the shortfall is suggested; order_from_proposals orders from it. Goods in quarantine bins do not count as available. With the Manufacturing app off, the proposals go by reorder level alone, and quarantine bins are still left out.
- The feedback file now also masks the names of your CRM contacts and leads, and the leads' company names, also while the CRM app is switched off.

## 3.9 (2026-12-20)

### Added

- Read this limit first: this release lists no signing key, so no outside app can be added. The check refuses a file signed by a key that is not on the list.
- add_app is the card that adds an app made outside ERPClaw to your books, after checks. Such an app comes as one signed file: the app's package with its signature inside it. A file with no signature is refused.
- Check the file first, on the computer that runs the books server: erpclaw-books-server --check-app WHEEL --backup DIR, with ERPCLAW_STAGED_APPS naming a folder for checked apps and ERPCLAW_MIGRATION_URL holding the database owner's address. Set ERPCLAW_APPROVED_APPS to the folder for approved apps and ERPCLAW_DATABASE_URL to your books' address too, so that the new app is checked beside the apps your books already approved. The command checks the signature, then what the app declares, then runs the app's changes to the database on a private copy of your books made from that backup, and prints one answer. It removes the copy after a pass or a failure and changes neither your books nor the backup; if the copy cannot be removed, the answer names it and the app is refused. Only a file that passes waits for the card, and the check approves nothing.
- For that copy and its temporary login, the database owner's user needs the CREATEDB and CREATEROLE rights. Without CREATEROLE the check refuses and says so. Use PostgreSQL 16 or newer for these rights.
- Limit of the check: it runs the app's code as your own system user, before you approve it. That code is given no login to your books, but it is not held in a sandbox, and it can read what your user can read, password files included. If your PostgreSQL server lets local users in without a password, the app's code can open your books as their owner.
- An outside app that asks to be the books' mail sender is refused. This does not stop an app's own code from sending data: it is not held in a sandbox.
- The add_app card shows what the app adds, what it connects to, which keys it needs, what it sends, who made it, the signature of AvanSaber's review, and what happens to your books. It is offered only while a checked app waits. Approving it needs the install_plugins right, it asks also when a posting limit is set, and it posts nothing. The books server needs the same ERPCLAW_STAGED_APPS folder, and --apps-dir DIR for the approved apps. A package that fails a check, has changed since it was checked, or was not tried on a copy of your books gets no approval.
- A yes records that exact package and runs nothing yet. To add the app, stop the books server, run erpclaw-books-update --apps-dir DIR as the owner and start the server again with the same folder. A new app is then switched off until its own switch-on card turns it on. A new version of an app replaces the old one after that update and stays on or off as before; an older version is refused.
- Another limit: an added app is not held in a sandbox; it runs inside ERPClaw. The Store build loads no outside app and refuses the check command and the folder.
- ERPClaw does not start with an added app whose files changed after your yes. An app whose signing key is revoked is not loaded, and books that use it are refused. A restore is refused when the backup records an added app and holds no matching approval for it.
- For people who write apps: the check command refuses a revoked key or signature, also when the engine still trusts the key.

### Fixed

- Books that use an app this engine does not have are refused by the backup, which names the app and its version before anything is written; opening the books and the update's check say the same words, also for an app that is switched off.

## 3.8 (2026-12-20)

### Added

- Withdraw a hosted model's consent. A person who may approve a hosted model consent may also withdraw one: ask for withdraw_hosted_consent and approve its card, which names the provider, the model, the connection, who gave the consent and when. You can also do it without the model, on the books server's waiting page, where a signed-in person with that right sees the live consents with a Withdraw button for each. The books write one audit row, and the next request to that model on that connection waits until a person approves a new consent card. Consents for other models and connections stay live until each is withdrawn, and a consent card for the withdrawn one that still waits can no longer be approved. A request that already passed the check finishes, and what was already sent cannot be recalled. A person without the right is refused with "Only a person who may approve a hosted model consent may withdraw one.", and when no consent is live the answer says there is nothing to withdraw. The consent card now says how to withdraw. Books marked for tests or demos skip the consent check, so a withdrawal there changes the record alone.
- Chat with more hosted models: OpenAI, Google Gemini and xAI Grok have routes of their own, and a local Ollama needs no key. Put the model in your chat settings with its provider and its key — openai/gpt-5.4-mini with OPENAI_API_KEY, google/gemini-3.5-flash with GOOGLE_GENERATIVE_AI_API_KEY, or xai/grok-4.3 with XAI_API_KEY. A session that asks for a model your settings do not name is refused before anything is sent. A hosted model asks for its own consent card, which names the model and its company. The local route, ollama-local/gpt-oss:20b at http://127.0.0.1:11434/v1, skips the hosted model consent while its requests stay on this computer; a remote address, a model key or an Authorization header ends that, and the consent is asked.
- For people who write apps, the app contract publishes more of what an author may use: the core helpers an app may import, listed on the contract page; a check whether an app is switched on in given books; reads that need no books connection, for what a manifest declares; a planned_areas field, which names the catalogue entries an app delivers when it is switched on; a slot filler calling a read service it declares, inside an approved card; and a ninth check in the author kit, which refuses an app that reads a private core name or another app's tables.

### Changed

- The hosted-model consent card now says that for a move-in file the check reads every row. Because the words changed, your books ask for consent once more for each hosted model.
- The key check stops password and key formats in more places, in the chat and at the books server's own door. A message you type that holds a key in a shape the check knows stays where you typed it and nothing is sent, and the notice names the kind of key, never the key; before, what you typed was sent unchecked. A reply from your books that holds a key is withheld whole, the chat gets one line, "(message withheld: it held a credential)", and the next read answers as before. The books server's pages and its core door read each value on its own, so ordinary words are not mistaken for keys. A value under a name such as password, token or api_key is withheld, also in camel case such as apiToken, with its place named and never the value. A refusal keeps its sentence and names the place, a waiting card that holds a key is held back from the list, and a log line that cannot be made safe is replaced by a fixed one. The upload page refuses a file before storing it when its name, or the contents of a text file such as a CSV, hold a key. The chat's check and the books' check hold the same shapes: Stripe payment keys and webhook signing secrets, model keys of Anthropic, OpenAI, OpenRouter, Google and xAI, cloud access keys, private key blocks, tokens, and a password inside a web address. Limit: the contents of a PDF or a photo are not checked. The hosted model consent card now says what the check covers, and that a photo or a PDF you attach may be sent without it; because the words changed, your books ask for consent once more for each hosted model.
- The feedback file masks keys with the same shapes the books' key check uses. A key is masked whole, also when two known shapes overlap inside it or another mask, such as an amount, sat over it, and the words around it stay. A feedback answer that holds a key is refused before it is saved.
- The switch-on and switch-off cards, the app list, the tools' descriptions, the chat's instructions and the guides now say app. The action names, such as switch_on_plugin and list_plugins, keep their names. A switch-off card now says "count unavailable" when it cannot count an app's open work. Asking to switch on an app that ships with ERPClaw but is not set up in your books is named as such, and the app list names those apps.

### Fixed

- A move-in file is now checked for passwords and keys in every row and cell before its card is shown, and again when you approve it. Before, the check read only what the card showed of the file, so a password in a later row could be saved. A file with a hit is refused. That check's refusal names the file, the row and the column number, never what the cell holds; a file that the upload page refuses first gets no row or column. A value in a password or key column counts too, also when your column map leaves the column out. Such a column is named exactly password, passwd, pwd, secret, token, authorization, client_secret, api_key, api_token, access_key or secret_access_key (capitals or small letters; a hyphen may stand for an underscore, or the underscore may be left out, as in api-key or apikey), or PayPal client ID or PayPal client secret. A name with other words, such as User password, or API key written with a space, does not count; there only a value the check knows as a password or key by its own shape is found.
- The mail password is bound to its company. Inside a card or a send of one company, the email app reads that company's saved mail password, and another company's is refused before it is read. Clearing the saved password needs the email app's approved card, with both the person who approved it and that company.

## 3.7.3 (2026-12-14)

### Added

- See what happened in your books with list_audit, newest first, 25 rows a page: the time, the person, the action, the document and its details, filtered by days, person, action or document type. list_persons lists the people of your books with each one's role in the company, and whether they were removed. Only a person with the administer_users right can use these two (the owner, as books are made).
- A card can change a person's role in the company to viewer (shown as Read only), bookkeeper or manager with change_person, or remove a person with remove_person. A removed person is signed out and loses every right in every company, and the cards they prepared that still wait can no longer be approved; nothing of theirs is deleted, and their name stays taken. Only a person with the administer_users right approves these cards (the owner, as books are made). The owner keeps every right and cannot be removed, and nobody changes their own role or removes themselves.
- The owner can set a posting limit with set_policy_limit, by a card that only the owner may prepare and approve. Then an entry of a kind marked routine, such as an invoice, a bill, a payment received or a journal entry, whose amount in your books' currency is at or below the limit posts at once, with no card to approve, in the name of the person whose chat asked for it, also a bookkeeper who may not approve. Its answer says "Posted within the owner's limit. Rechecked before saving.", and the audit trail marks it. Taking back delivered goods that are not yet invoiced (record_sales_return), stock write-offs and taking a kit apart are routine too, and so is a journal entry that credits the bank. Money going out, such as paying a supplier or refunding a customer, a credit note, also one for goods a customer returns, mail to a customer or supplier, a return to a supplier, cancels, reversals, removals, a write whose card states no amount, such as a new customer or an item's price, and a card that an approval rule sends to its approver still ask. With no limit, as books start, every write asks as before. list_policy_limits and the books server's /policy page show the limit and the kinds of write that always ask.
- Approval rules by amount, in the new Approval rules app, which a card switches on. A rule names a write whose card can state an amount, such as record_bill, a from amount in your books' currency, the approver, and whether it applies to everyone or to one person (set_approval_rule, remove_approval_rule, list_approval_rules). The owner approves rule cards. A card's amount is matched first against the rules for the person who made the card, and only when it reaches none of them against the rules for everyone. When the amount reaches a rule, the card's approver group includes the person named by the highest rule reached, the people named by higher rules from the same set (the person's own rules or the rules for everyone), and the owner. The books leave out removed people and the person who made the card. When only the owner is left, the card waits for the owner. The card follows the usual rights when no rule is reached or nobody is left. Name an approver who has the right to approve the change. The books refuse approval from anyone without that right.
- On the waiting page you can select several cards and approve them at once with "Yes, approve selected". Each card is checked and saved on its own, as if you said Yes to it alone, so one that fails does not stop the others, and the page shows a count such as "2 posted, 1 refused." and a line for each card with its own result.
- Feedback about the app is off until the owner switches it on by a card (consent_feedback). Then a person's feedback is saved in your books in their own words, by a card that also shows what goes into the feedback file (give_feedback). The owner downloads that file on the books server's /feedback/file page, or reads it in the chat with get_feedback_file. Its scan takes out keys, passwords, links, mail addresses, ids, amounts and phone numbers in the shapes it knows, and the names of the company, its customers, suppliers, items and people written exactly as your books hold them, except the owner principal's name and names under two letters. Other text stays, such as 40 dollars or a street address, so the consent card asks the owner to read the file before sending it. The consent card also says that ERPClaw itself sends no feedback anywhere, that what you type in the chat, and the file when you ask to see it there, go to the model's provider, as any chat does, and that the owner chooses whether to send the file. A card switches feedback off again (withdraw_feedback_consent); the feedback saved so far stays in your books, and the file can no longer be taken.
- Give an item a default bin in a warehouse with set_default_bin. On receive_purchase_order and record_goods_received, a line that names no bin then puts its goods into that bin, and the card says so; a bin named on the line always wins. Setting it again changes it, and it posts nothing. If the default bin is not active, the goods stay outside bins, and the card says that too.
- The first part of manufacturing, in the Manufacturing app, which a card switches on. Save a bill of materials, the list of what one product is made of, with mfg_bom_save (each save makes a new revision), and read them with list_boms and get_bom. build_kit builds kits from their components by the kit's bill of materials: the components leave stock at their book cost, and the kit comes in at exactly that total. unbuild_kit takes kits of one build apart again, usually at that build's own cost.
- Work orders: create_work_order makes one from a bill of materials or from components you name, and release_work_order releases it, which fixes what each finished unit consumes. complete_work_order records finished units in parts, with any scrapped: each part consumes its components at book cost, those of the scrapped units included, and the good units come in at that total. close_work_order closes a released order, even short of its quantity, with nothing more posted. cancel_work_order undoes the bins its completions and components used as it reverses every completion, newest first: the finished goods leave the bin they went into, and the components go back into the bins they came from. A new open work orders report lists the draft and released orders with what was ordered, completed and scrapped, and what is still to make. Each work order's traveler, a PDF of the order with its components and what was completed so far, opens on the books server for a signed-in person who may read the books, at /documents/ followed by the order's number and .pdf, such as /documents/WO-2026-00001.pdf.
- Work centers and operations: add_work_center adds a work center with the cost of one hour there and its expense account (change_work_center, archive_work_center, list_work_centers), and add_operation adds a step with its work center and its minutes for one unit (list_operations). A bill of materials can list its operations. Releasing a work order fixes the operations' cost at that day's rates, and each completion takes its share into the value of the good units, credited to each work center's expense account. There is no record of actual hours, no work in progress and no scheduling.

### Changed

- The hosted-model consent card now says that your books answer the model only after you approve and that, once consent is live, what you type goes to the model's provider with the conversation so far. Your books refuse a change when their key check finds a password or key in a format it knows. For a move-in file, the check reads only what the card shows of that file. What you type in the chat is sent unchecked. Because the words changed, your books ask for the consent once more for each hosted model they are used with. A change in which the key check finds a password or key is now refused with "That change holds something shaped like a password or key, so nothing was saved. Give a key only in the secure field, never in the chat."
- Cancelling or reversing stock now undoes it in the bins it used, and the card names each bin. cancel_purchase_receipt and reverse_goods_received take the goods out of the bin the receipt put them into; before, such a cancel was refused, with words that said to move the goods out of the bin first, only when the stock outside bins could not cover it, and otherwise it took the goods from the stock outside bins and left the bin as it was. cancel_stock_movement puts the goods of a write-off or a count loss back into the bin they left, takes a count gain out of its bin, and takes a move's goods out of the bin they went into and back into the bin they came from. return_to_supplier with no bin named takes the goods from the bin their receipt put them into. When a bin no longer holds enough to undo, the reversal is refused with the bin and what it holds now. Stock that went in or moved before 3.7 carries no bin, so its reversals work as before, and customer returns on a credit note still go to the stock outside bins.
- In a warehouse with bins, plan_stock_count now gives an item that a bin holds one line for each bin that holds it, and an "unassigned" line for its stock outside bins when there is any; an item that no bin holds gets one line for the whole warehouse, and items kept in lots are still counted by lot for the whole warehouse. The count sheet has a Bin column, a count line for a bin is checked against that bin, a count can name "unassigned" for the stock outside bins, and one record_stock_count can hold several bins of the same item. When a plan line holds one figure for the whole warehouse and the item is now in several places, counting it in one place is refused, with each place named; before, the card only warned.
- Currency names now follow ISO 4217, the international standard, such as "Yuan Renminbi" for CNY. No currency's decimal places change, so no stored amount changes: TWD keeps 0 and UYI 4, where ISO 4217 says 2 and 0. New books also know eight more ISO codes: BOV, CHE, CHW, MXV, USN, VED, XAD and ZWG. Books made with an earlier version do not gain them, and their upgrade log says so. CNH and ZIG, which are not ISO codes, are removed from books that never used them and kept where they are used.
- A new company set up for the United States gets four more accounts, 3130 Owner's Capital, 3220 Owner's Draws, 6850 Interest Expense and 6860 Income Tax Expense, so 62 accounts under its six groups. Its contra accounts, such as 1490 Accumulated Depreciation and 4130 Sales Returns, now have their own normal side. A credit note there that gives back no tax posts to 4130 Sales Returns instead of 4100 Sales; one that gives back tax posts to 4100 Sales, as a taxed invoice does. Existing books keep their chart.

### Fixed

- receive_purchase_order with several serial numbers on one line (a first serial and a count) now saves. Before, its card showed, but approving it was refused with "Nothing was saved: The stock service answered without an entry for each line, so nothing was saved."
- A cash account can now pay for goods paid on the spot in record_goods_received and for a supplier payment in pay_supplier, and take a starting balance in record_opening_position, which then counts as an opening entered by hand, as a bank balance does. Before, each refused a cash account, though ERPClaw offered cash accounts there. A group account, a frozen account, another company's account and other account types are still refused, and with no account named, ERPClaw still uses your bank account.
- In the full-screen chat beside an editor, a photo or a PDF that the editor's file mention names (with its lines, such as #3-7) now gets "Photos are sent only from the chat page, where ERPClaw asks you first.", and the rest of the message still goes; a message of the mention alone sends nothing. The chat knows a photo or a PDF by the ending of its name, read without the lines after the name: .apng, .avif, .bmp, .dng, .gif, .heic, .heif, .ico, .jfif, .jpe, .jpeg, .jpg, .jxl, .pdf, .png, .svg, .svgz, .tif, .tiff or .webp. Before, the chat server refused the whole message with its own error, and the typed text did not go; a mention of any other file, or of a name the chat does not read as one of these, is still refused whole that way. The file reached the model's provider neither before nor now.
- Approving an exchange rate you named with set_exchange_rate no longer asks twice when the reference rate service is slow, fails or publishes a new rate before your Yes: it saves at the first Yes, and the card's reference line stays as it showed. A rate taken from the reference service itself is still asked again when that rate changes.
- The note about Exif data in the 3.6.2 changelog now specifies "a JPEG of up to 2000 by 2000 pixels and about 3.9 MB".

## 3.6.2 (2026-12-13)

### Fixed

- The full-screen chat refuses photos and PDFs before anything is sent. Send them from the chat page, where ERPClaw asks you first. The text of the message still goes. In 3.6 a photo or a PDF pasted or dragged into the full-screen chat went to the model's provider with no question; for a HEIC photo its file path went as text, and a JPEG of up to 2000 by 2000 pixels and about 3.9 MB went with its Exif data (such as where it was taken).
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
- Refusals that put something off to a later version now say why and, where there is a way, what to do instead, such as for removing a statement that holds lines from your bank feed (reconcile it as it is), merging a group account (merge each account under it, or change the parent group), a pay link from a provider that is not available (the provider to use), an opening stock balance for an item tracked by lot (receive it with its lots), a tool or setting the books do not offer, an app that is not first-party, a backup made at another core revision (if the backup is newer than this installation, restore with upgrade asks you to update ERPClaw first), and updating books whose app is missing.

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
- App authors can use `erpclaw-plugin-kit` to check an app's manifest, load it with its declared dependencies and switch it off and back on with data in the books.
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

- If your books already hold an app that is switched off, asking to install it offers a card to switch it back on.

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
- With the exchange rates app switched off, you can enter an explicit rate without fetching a reference rate. The `bills.csv` export keeps the same columns, including currency, for home-currency bills and for a mix of home- and foreign-currency bills.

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
- Email: the folder connector writes messages as .eml files in demo or evaluation books. In books without either mark it leaves them queued. The email app sends through your own mail server over SMTP with verified TLS, after you approve a sender-settings card.
