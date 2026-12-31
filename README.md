# ERPClaw

ERPClaw keeps the books of a small business: customers and suppliers, invoices and bills, payments, stock, bank, tax and reports. You do not fill in forms. You write what you want in plain words, for example *Invoice Acme Ltd for 3 hours of consulting at 150 dollars an hour*, and an AI model of your choice prepares it.

**You stay in control.** The AI can read your books, but it cannot change them. Each change (an invoice, a payment, a bill) comes to you first as a card. The card shows what will go into the books. Nothing goes into the books until you click Yes on the card. The one exception is yours to make: as the owner, you can set a posting limit, and routine entries within it then post with no card.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/how-it-works-dark.svg">
    <img src="docs/images/how-it-works-light.svg" width="860" alt="How ERPClaw works, in four steps. 1. You write: Invoice Acme Ltd for 3 hours of consulting at 150 dollars an hour. 2. The AI prepares a card with the invoice and its total, 450.00. 3. You click Yes, go ahead. 4. The invoice goes into the books. Below the steps: the AI can read your books, but it cannot change them, except routine entries within a posting limit that you, the owner, set.">
  </picture>
</p>

## See it work

A real conversation on new books, with the default model:

<p align="center">
  <img src="docs/images/first-invoice.gif" width="860" alt="The ERPClaw chat page. The owner asks for an invoice to Acme Ltd for 3 hours of consulting at 150 dollars an hour. A card shows the invoice with its line and its total, 450.00, and the buttons Yes, go ahead, No and Change something. The owner clicks Yes, go ahead. Then the owner asks who owes money, and ERPClaw answers that Acme Ltd owes 450.00.">
</p>

## On a Mac: the app

On a Mac with Apple silicon, you can use the ERPClaw app instead of this guide. The app holds the books, their database and the chat. You do not install anything else. You need access to an AI model (see First start).

- **Download:** [ERPClaw for Mac 1.1.1](https://github.com/avansaber/erpclaw/releases/tag/mac-1.1.1) (ERPClaw-1.1.1-19.dmg, 193 MB).
- **You need:** macOS 13 or later, and a Mac with an Apple M1 chip or a later one. To check: open the Apple menu, then About This Mac.
- **Apple checked the file** for malicious software (notarization). It is signed by AvanSaber Inc.
- **To check the download** (optional): in Terminal, `shasum -a 256 ~/Downloads/ERPClaw-1.1.1-19.dmg` must print `30e964fdadea7062fb46c2b39feb49e80d9f91924814d5d492e5667fa08721f1` and then the file name.
- **Install:** open the file, and drag ERPClaw to Applications. If macOS asks whether to open an app from the internet, click Open.
- **First start:** ERPClaw asks for your AI model: its address, its protocol, the model name and, if your provider needs one, an API key. Then it asks for your company name, your currency and a folder for daily backups. Creating the books can take several minutes. Then you allow the address of your model. On Home, click New session to start a chat.
- **Your books stay on your Mac.** What you ask, and the parts of your books that the AI reads to answer you, go to the AI provider that you choose. Payment links, bank feeds, exchange-rate lookups and email send data only when you use them. Read the [privacy policy](https://www.erpclaw.ai/privacy/).

## Is this guide for you?

This guide installs ERPClaw 3.16.2 on your own computer from its source code. Your books are kept on your computer, in your own database. What you ask, and the parts of your books that the AI reads to answer you, go to the AI provider that you choose. When you use them, pay links, bank feeds, exchange rates, email and the online shop also send to their own services: the payment provider, the feed provider, the rate service, the mail server you set up and your shop.

- **You do not need to be a programmer.** You copy each command from this guide into a terminal and press Enter. Each step starts with a short line that tells what the step does.
- **Plan about one hour** for the first install. For most of that time, the computer downloads and builds.
- **Choose a model in step 7.** Claude from Anthropic is the default and needs a provider key. Local Ollama needs no model key.
- **If a step shows an error,** stop there, and read "When something goes wrong" near the end of this guide.

**A terminal** is a window where you type commands.

- On a Mac: open Finder, then Applications, then Utilities, then Terminal.
- On Ubuntu: press Ctrl, Alt and T together.

To run a command, copy all the lines of one grey box, paste them into the terminal, and press Enter. When a command asks for a password or a secret, nothing shows while you type or paste. That is normal.

You use three terminal windows. Keep each one open until the end of step 9:

| Window | What it is for |
|---|---|
| Window 1 | Steps 1 to 4, and a new sign-in code when you need one |
| Window 2 | The books (step 5). They run while this window is open |
| Window 3 | Steps 6 to 8. The chat runs in it while it is open |

To open a new window: on a Mac, press Command and N in Terminal. On Ubuntu, press Ctrl, Shift and N.

## How you use it each day

After the install:

1. The database starts by itself when your computer starts. Only in WSL or a container, start it first with `sudo service postgresql start`.
2. In one terminal window, start the books with the command of step 5.
3. In a second window, start the chat with the commands of step 8. Paste the books token, enter the model key if your route needs one, and type your chat password.
4. Open `http://127.0.0.1:8201` in your browser. Type your chat password and click Connect.
5. Ask in plain words, for example *Who owes me money?*, *List my open invoices.* or *Invoice Acme Ltd for 3 hours of consulting at 150 dollars an hour.*
6. When a card comes, read it. Click Yes, go ahead only if it is right. Nothing goes into the books without your Yes, except routine entries within a posting limit that the owner set (see "New in 3.14").
7. To stop, press Ctrl and C together in each of the two windows.

If the chat shows the books sign-in card again, make a new code (see "A sign-in code does not work" in "When something goes wrong"). Make a backup often (see "Back up and update").

## How it works

It has three parts:

- **The books server** (`packages/`, `plugins/`): the ledger and the areas of the books (sales, purchases, stock, bank, tax, currencies, reports, the year end, exports). It gives the model its actions as MCP tools, and it serves the approval page.
- **The chat program** (`chatside/`): built from [opencode](https://github.com/anomalyco/opencode) with ERPClaw's patches. It runs on your computer and shows the chat as a web page. It talks to the model you choose and to your books server.
- **The approval card.** The model can read your books, but it cannot change them. Every change (an invoice, a payment, a bill) comes back as a card in the chat. You read the card, and you approve or decline it. Only then does anything reach the books, except routine entries within a posting limit that the owner set: those post at once.

What ERPClaw promises:

- Nothing reaches the books without a card that a person approved, and the model never approves one. The one exception is yours to make: as the owner, you can set a posting limit, and routine entries within it then post with no card.
- The ledger is append-only. An undo is a reversing entry, never an edit.
- Amounts are exact decimals, and every entry balances.
- Totals and ids on a card come from the books server. It finds the names and numbers you send and refuses ones it cannot find.

ERPClaw works with models that opencode supports with tool calling. With your books, a model that opencode reaches through an add-on called an AI SDK package does not work (step 7), and a `muse` model works only at its own address, `api.meta.ai`. How well ERPClaw reads your words depends on the model.

## New in 3.16

ERPClaw 3.16, which this guide installs, lets a developer try an app of their own in the chat, in demo books. `erpclaw-demo-books create` makes demo books in an empty PostgreSQL database, and `erpclaw-demo-books add WHEEL` adds the app there, switched off. The app is not signed and not reviewed, and the card that switches it on says so. The test or demo mark alone no longer lets an app that is not signed run. It runs only in books made as demo books, and not while another database on the same PostgreSQL server holds books that are not demo books; the [changelog](CHANGELOG.md) names the databases that are passed over.

Its patch 3.16.1 is a release of repairs. A stock movement can no longer be dated after today. The backup part of this guide now says that the dump holds no stored files and how to copy them, and books restored under another database name start once their files folder is copied. An approval rule holds every way that ERPClaw's own apps make its kind of document, and an entry at an exchange rate that you name always asks for a Yes. It also repairs the dark theme of the chat page, the Purchases by vendor report and a refund whose payment was undone. The full list is in the [changelog](CHANGELOG.md).

Its patch 3.16.2 shows a card for your OK in the conversation whose request made it and in no other, so Yes, No and "Change something" there answer that card only. It also brings an open tab of the chat page back at its own conversation after an update, and keeps the photo notes and the help card off the buttons of a card.

## New in 3.15

ERPClaw 3.15 added these since 3.14.8. Its last release, 3.15.4, lets an older conversation go on after a restart of the chat server, gives a delivery and a sales return with no unit the warning about cases when the count could be whole cases, and shows the chat server's answer in the conversation when the chat page does not know the model of your settings. 3.15.3 lets a sale line name the unit of its count and price, warns when a line looks like cases, says "Everything matches" about a move only when the list of all balances was compared, and no longer stops a chat because the sealed text of a model's reasoning looks like a key. The full list is in the [changelog](CHANGELOG.md).

- **The tax of an item.** An item holds its tax for sales and, outside US books, for purchases, and your books can have a normal tax. An invoice, the invoice of an order or a quote, a service visit bill and a time bill take the item's tax, else the normal tax; a counter sale takes the item's tax, else the till's tax. A card that adds no tax where one is due asks for your Yes, also within a posting limit.
- **An invoice date.** An invoice takes a date and a due date, also a past day in an open month.
- **Price lists on every sale.** An invoice, a quote, a repeating invoice, a counter sale and the parts of a service visit take the rate of the customer's price list, and an order or a quote at the list price keeps whether its tax comes on top.
- **Units on a sale.** A line of an invoice, an order, a quote or a counter sale can name the unit of its count and its price, such as 5 boxes of 6 at 18.00 a box. A line of a delivery, a change of an order, a credit note or a return of delivered goods can name the unit of its count. A return at the till takes stock units. The books and the printed document keep stock units. On an invoice, an order, a delivery, a credit note, a return of delivered goods, a quote or a counter sale, a line with no unit that looks like cases gets a warning, and its card asks for your Yes, also within a posting limit.
- **Tax owed** is the balance of the tax account. The sales tax report also shows the sales and the purchases that no tax holds.
- **Refunds stand on the invoice.** A refund no longer undoes the payment or changes a closed bank statement. A deposit can be given back, and a credit note can take back postage or a fee.
- **Bank statements** close with the checks that are not at the bank yet. An old check can be taken off that list, and a closed statement can be opened again.
- **Freight follows the goods** into another warehouse, back from a customer and into a product; the share of goods that left goes to cost of goods. A delivery takes more than one freight.
- **Lots.** Goods that a customer sends back go into the lots they left from, and a lot is worth its part of the stock value.
- **The till** counts the money that came into or left the drawer outside the till, and takes a return on a later day or at another till.
- **Profit and loss on the cash basis** reads the whole ledger, without sales tax, and names each amount that is not in the profit.
- **Names.** A name finds a record only when each word you say is a word of its name; a similar name is a question.
- **The earlier books.** Say once, with set_earlier_books, whether your earlier books counted money on the cash basis; the sign-off of a move asks it when old invoices or old bills were open. With yes, the cash report counts old invoices and old bills on the day they are paid, without the tax inside them.
- **Wages on the cash basis.** The cash report counts wages on the day they are paid. A payment can say that it paid a pay run, wages of the opening balance, wages booked by hand, or more than was owed, and the report names that rest.
- **Also:** a pay run is not posted twice, aged payables gives a delivery without a bill the day you can expect to pay, and income by customer is without sales tax. An account can be named by its number and its name. The job cost report names the customer's invoice lines without a job. A shop fetch says what waits. The check of the move names a delivery recorded by hand. A question about one tag shows costs and income. Purchases by supplier counts every payment that stands. The card of a bank statement names another amount only when it is near.

**Limits that are gone.**

- An invoice, a quote, a repeating invoice and a counter sale no longer leave out the customer's price list.
- A credit note or a sales return can name a lot.
- The share of a freight on goods that were sold no longer stays in freight expense.
- A part refund of a card sale no longer undoes the whole payment or opens a closed bank statement.
- A check that the bank pays in the next month no longer keeps a statement open for ever.
- A deposit can be given back, and a credit note can take back a line with no item, such as postage.
- A shop refund of an order with shipping posts.
- A name with a few letters wrong no longer posts to another customer, supplier or item without a word.
- The cash basis counts wages when they are paid, in books that hold a pay run, and an entry that paid a pay run can be undone. It still refuses where it cannot tell what a payment on a wage account paid: it names the entry, its day and the open part. Say on the link card what the entry paid, then ask for the report again.
- Money paid on old invoices and old bills no longer stays out of the cash report when your earlier books were on the cash basis.
- An old invoice from the move that you cancel no longer keeps its old number, so the right one can have it.

**Limits that stay**, each with its way out.

- An invoice in a foreign currency cannot be given a credit note, a discount or a write-off yet. If it has goods, it also cannot be cancelled once that item's stock in that warehouse has moved again, until each later movement is undone. The card that makes such an invoice says so before your Yes: check its lines then, and cancel it at once if it is wrong.
- A bill that took over what was owed on a delivery cannot be cancelled or credited later. Compare it with the supplier's paper before your Yes.
- The sale of an asset takes no tax. When tax is due on it, make an invoice for the sale with its tax, and name the income line of that invoice as the money of the sale.
- A freight in the cost of a product that a build made cannot be undone until that product is taken apart, or its completion is cancelled. When the product was sold or left the stock another way, the freight stays.
- An order or a quote line made before 3.15.0 does not know whether its rate came from a price list, so its invoice reads the rate as the item's own price when it is that price, and the answer says so. Name the tax on the invoice when that is not what you meant.
- A price list keeps only its latest rate, and a repeating invoice keeps the rates it stored. Change the repeating invoice to give it a new rate.
- A credit note made before 3.15.0 on a sale at 0% leaves that sale in the tax report. Undo the credit note and record it again.
- The parts of a product that is taken apart come back without their lot. Name the lot by hand.
- The books keep the price of one stock unit with 4 places. A case price that would change the amount is refused, and a case that is cheaper than its pieces cannot be kept as a price. Give the price of one piece.
- A move that you signed off without the list of all balances can no longer be compared as a whole, because the books take no such list after the sign-off. Bring that list in first.
- A kit built on a day after today, in books from before 3.16.1, blocks its kit and its parts until that day, and it cannot be undone before that day. Stock dated after today is refused since 3.16.1.

## New in 3.14

ERPClaw 3.14 added these since 3.6.2. The full list is in the [changelog](CHANGELOG.md).

**Books in one file.**

- **SQLite edition:** your books in one SQLite file, for one person on one computer, beside PostgreSQL, which stays the main kind. Its main limits: one person owns and approves, the database has fewer guards than PostgreSQL books have, and outside apps cannot be added. See [Or: one file for the books (SQLite)](#or-one-file-for-the-books-sqlite).

**Apps.** A card switches each one on.

- **Point of sale** (needs Sales): sell over the counter at a till, take returns, and close each session with your drawer count. A counter sale is a routine entry, so within your posting limit it posts with no card.
- **Online shop:** bring a WooCommerce shop's orders and refunds into the books through the Sales app, one card for each. The books read the shop once a day and when you ask. The app's key is sent to your shop's host. It posts no payouts and no shop fees. A refund posts its goods and the postage that the shop names; a refund of an amount only is left to you.
- **Budgets:** monthly expense budgets, set to warn or to stop. They check bills, expenses, journals, expenses booked from a bank line, recategorizing and the payment provider's fees and chargebacks. On pay runs, depreciation and asset disposals they only warn, even under a stop budget. No other posting is checked.
- **Projects and time:** projects, tasks and time, and a sales invoice for the time to bill.
- **Fixed assets:** an asset register, monthly depreciation, and the sale or scrap of an asset.
- **Ledger file link:** write your postings into a journal file for QuickBooks Online, which you import there yourself.
- **Payroll import:** bring a payroll provider's totals into the books. It runs no payroll. Link each bank payment to the pay run it pays, and see what is still open. A payment can also say that it paid wages of the opening balance, wages booked by hand, or more than was owed. The cash basis counts wages when they are paid: the cost of a run or of wages booked by hand by the share that is paid, on the day of the payment, and an undone payment comes off on the day of its undo. If you paid more than the pay run owes, say it on the card. The report names the rest as "Wages paid, more than owed", and it is no cost. Old wages count on their own cost account when your earlier books were on the cash basis; else the report names them. While a part of a payment on a wage account has no answer, the cash basis is refused and names the entry, its day, the open part and the account.
- **CRM, Quality and Maintenance:** leads and opportunities; inspections and complaints; customers' equipment and service visits.
- **Manufacturing:** bills of materials, kits, work orders, work centers and operations, planning what to make and buy, and logging actual time.
- **Approval rules:** amount ranges for a kind of change, such as a bill, for everyone or for one person. A rule for one kind of change holds every way that ERPClaw's own apps make it: a rule for invoices also holds an invoice from a quote, an order, project time, a service visit, a repeating invoice, the online shop, the till or a draft, and its card says so. Journal entries are their own kind: to hold them too, set a rule for journal entries. Each range starts at its rule's amount and ends just before the next rule's amount in the same set, if there is one. The card uses the preparer's own rules first and checks the rules for everyone if it reaches none of the preparer's rules. Name someone with the right to approve the change. The books refuse approval from anyone without that right.

**Who does what.**

- **Who did what.** Ask for the audit trail: what happened in your books, newest first, with the time, the person, the action and the document. Ask for the people of your books and their roles. Only a person with the administer_users right can read these: the owner, as books are made (no role below owner holds it).
- **People.** A card can change a person's role (read only, bookkeeper or manager) or remove a person. A removed person is signed out and loses every right; nothing of theirs is deleted. Only a person with the administer_users right approves these cards: the owner, as books are made.
- **A posting limit.** You, the owner, can set a posting limit by a card. Then routine entries, such as an invoice, a bill, a payment received or a journal entry, whose amount is at or below the limit post at once with no card, also when a bookkeeper asks for them. An entry that an approval rule sends to another person for approval still asks. So does an entry at an exchange rate that you name: for an approval rule it counts at the higher of the named rate and the rate stored for that day, and its card warns when the two are more than 5% apart. So does an invoice whose card warns that goods would leave your stock a second time, and, in books with a sales tax, an order's invoice that names no tax for a customer who is not tax exempt. So does a bill for a purchase order line that has tax, when you say nothing about the tax on that bill line. A rule whose only approver is you does not stop your own entries: within the limit they post with no card. The answer says so, and the audit trail marks them. With the Budgets app switched on, spending that goes over a budget set to warn also asks, and spending that goes over a budget set to stop is refused. Taking back delivered goods not yet invoiced, stock write-offs, taking a kit apart and a journal entry that credits the bank are routine too. Money going out through a payment, such as paying a supplier or refunding a customer, credit notes, also for goods a customer returns, mail, a return to a supplier, cancels, reversals, removals and changes with no amount on their card, such as a new customer or an item's price, always ask. With no limit, which is how books start, every change asks.
- **Several cards at once.** On the waiting page, select several cards and approve them together. Each one is checked and saved on its own, and shows its own result.

**Models, consent and keys.**

- **More models.** OpenAI, Google Gemini, xAI Grok and a local Ollama (step 7).
- **The hosted model's consent card** says that nothing goes to the provider until you approve, including what you type, a photo or file you add, and your books' answers. The chat page, the full-screen chat, and the `erpclaw run`, `mini` and `acp` commands all check for your approval before every request. Your books refuse a change when their key check finds a password or key in a format it knows. For a move-in file, the check reads every row. Because the words changed, your books ask for consent once more for each hosted model.
- **A consent names the address.** The chat program tells your books the host and port it sends your model's requests to. The card's details and the list of consents to withdraw show that address, and your yes holds for it alone: another host or port asks again, while a changed path on the same host and port does not. A model whose address the books fix themselves shows that one: a `muse` model's card shows `api.meta.ai`, and the books refuse its requests unless the chat program sends them to that address on port 443. If the server at your model's address sends your request on to another address (a redirect), the chat does not follow it, on the same host or another: nothing more is sent, the chat says so, and you put the right address in your chat settings. If your own environment sets a proxy (`HTTPS_PROXY` and the like), the card does not show it. A consent given before the books kept the address no longer counts, so your books ask once more; it stays in the list and you can still withdraw it. When the books cannot read the address, they refuse the request and say what to do. This needs the new books and the new chat program together (see "Back up and update").
- **Withdraw a consent.** A person who may approve a hosted model consent may also withdraw one, by a card or on the books server's waiting page. The next request to that model on that connection then waits for a new consent. A request that already passed the check finishes, and what was already sent cannot be recalled.
- **The key check** works in more places, in the chat and at the books server. A message you type that holds a key in a shape the check knows is not sent, and a reply from your books that holds a key is withheld whole. The contents of a PDF or a photo are not checked. A model's own sealed reasoning is not checked when it goes back unchanged to the same provider, model and address that sent it, in the same conversation. When the chat cannot know that, and the text looks like a key, it is left out.
- **Feedback about the app.** It is off until you switch it on. Then people can save their feedback in your books, and you download a feedback file. When the app makes the file, it masks keys, passwords, ids, links, mail addresses, phone numbers and amounts in the shapes it knows, and the names of your company, customers, suppliers, items and people written exactly as your books hold them, also the names of your CRM contacts and leads and the leads' company names. The owner principal's name and names under two letters are not taken out. Other text stays, such as 40 dollars or a street address, and the scan can mask a whole answer, so read the file before you send it. ERPClaw itself sends no feedback anywhere. Messages you send in the chat go to the model's provider. If you ask for the file there, the provider can see it. You choose whether to send the file.

**Also.**

- **Apps made outside ERPClaw.** A card can add one after checks, but this release lists no signing key, so no outside app can be added to real books. A developer can try an app of their own in demo books, with `erpclaw-demo-books`. The app is not signed and not reviewed there. An added app is not held in a sandbox: its code can read all that your computer user can read. To write one, read [Build an app](docs/developers/build-an-app.md).
- **Bins.** Give an item a default bin for its receipts. Cancels, reversals and returns to a supplier use the bins the goods used (stock that went in or moved before 3.7 carries no bin). A pick list leaves quarantine bins out.
- **Currencies and the US chart.** Currency names now follow ISO 4217, and no amount changes. A new company in the United States gets four more accounts: Owner's Capital, Owner's Draws, Interest Expense and Income Tax Expense.
- **Fixed:** a purchase receipt with several serial numbers on one line saves; a cash account can pay a supplier and goods paid on the spot; approving an exchange rate you named no longer asks twice; and in the full-screen chat beside an editor, a photo or a PDF the editor names gets the chat's words, and your typed text still goes.

## Feedback files

If you try to send a message from the chat composer and the app recognizes a key, the message stays there and nothing is sent. When the app makes a feedback file, it masks Stripe live secret keys, Stripe live restricted keys, Stripe webhook signing secrets, Google AIza API keys, Anthropic API keys, GitLab access tokens and Hugging Face access tokens in shapes it knows. If the app's key check holds the reply, the chat gets only a notice. Read the file before you send it.

## What you need

- **A computer with Ubuntu 24.04, or a Mac with Apple silicon.** To check a Mac: open the Apple menu, then About This Mac. The Chip line must name Apple M1 or a later chip. This version has no chat program for Intel Macs, and this guide does not cover Windows. (The chat program builds for the targets `linux-x64`, `darwin-arm64` and `windows-x64`.)
- **On a Mac, [Homebrew](https://brew.sh)**, the usual tool that installs other tools. Its page shows the one command that installs it. Its set-up also installs Apple's command line tools, which include git.
- **PostgreSQL 15 or newer**, the database that keeps your books. Step 2 installs it. Our tests run on PostgreSQL 18.
- **git**, **curl**, **unzip** and **[Bun](https://bun.sh) 1.4.4**, to get the code and to build the chat program. On Ubuntu: `sudo apt install git curl unzip`. A Mac already has curl and unzip. Step 6 installs Bun.
- **[uv](https://docs.astral.sh/uv/)**, which installs the Python parts of ERPClaw, and Python 3.12 for them. Install it with this command, then open a new terminal window: `curl -LsSf https://astral.sh/uv/install.sh | sh`
- **A model with tool calling.** Step 7 gives the model and key names for the hosted choices, including Claude through Anthropic, Gemma through Ollama Cloud and Qwen through OpenRouter. For local Ollama, skip the model key step.

## 1. Get the code

**In short:** this downloads ERPClaw into a new folder, `erpclaw`, and installs its Python parts. Use window 1. A new window starts in your home folder, so the folder is `~/erpclaw`.

```
git clone https://github.com/avansaber/erpclaw.git
cd erpclaw
uv sync --locked --no-dev --python 3.12
```

## 2. PostgreSQL: one database, two roles

**In short:** this installs PostgreSQL, the database that keeps your books, and makes two database users for ERPClaw. You choose a password for each, and you save both in a file that only you can read. Use window 1.

The books use two roles. The **owner** role owns the database and makes its tables. The **runtime** role is the only one the books server uses: it gets exactly the rights it needs, and no more.

Each `createuser` asks for the new role's password twice, so the password is never in your shell history or the list of running programs. Choose two different passwords, and keep them in your password manager.

On Ubuntu. The first `sudo` asks for your own computer password. The `sudo service postgresql start` line is needed only if PostgreSQL is not running yet, for example in a container or WSL:

```
sudo apt install postgresql
sudo service postgresql start
sudo -u postgres createuser --login --pwprompt erpclaw_owner
sudo -u postgres createuser --login --pwprompt erpclaw_rt
sudo -u postgres createdb -O erpclaw_owner -T template0 erpclaw
```

On macOS (Homebrew), your own user is the database's superuser:

```
brew install postgresql@18
brew services start postgresql@18
createuser --login --pwprompt erpclaw_owner
createuser --login --pwprompt erpclaw_rt
createdb -O erpclaw_owner -T template0 erpclaw
```

If your terminal does not find `createuser`, run this line, then the `createuser` and `createdb` lines again: `export PATH="$(brew --prefix postgresql@18)/bin:$PATH"`

Do not grant the runtime role anything yourself. ERPClaw sets its rights in the next step, and the books server refuses to start if the runtime role can do more than it should (a superuser, a role that owns the database, or one that can create objects in it).

Give PostgreSQL the two passwords in your own password file, `~/.pgpass`. PostgreSQL reads it by itself, so no password is ever part of an address, a command or a setting. Open it in a text editor: `nano ~/.pgpass` opens a simple one in the terminal, and makes the file if it is not there. Add these two lines, each with the password you chose for that role. The `*` in the third field lets the same line serve every database of that role, such as a restored copy (see "Back up and update"):

```
localhost:5432:*:erpclaw_owner:the-owner-password
localhost:5432:*:erpclaw_rt:the-runtime-password
```

In nano, press Ctrl and O, then Enter, to save, and Ctrl and X to close it. Then make the file readable by you alone:

```
chmod 600 ~/.pgpass
```

Then write the two addresses, which hold no password, into a file `~/.erpclaw-db` in the same way (`nano ~/.erpclaw-db`):

```
ERPCLAW_MIGRATION_URL=postgresql+psycopg://erpclaw_owner@localhost:5432/erpclaw
ERPCLAW_DATABASE_URL=postgresql+psycopg://erpclaw_rt@localhost:5432/erpclaw
```

## 3. Make the books

**In short:** this makes your empty books in the database. Run it once, in window 1. At the end it prints a line that starts with `books made, company`.

The command uses the owner login to create the tables, record the installed apps and grant the runtime role its permissions. If the books already contain a company, the command refuses and leaves them unchanged.

```
set -a; . ~/.erpclaw-db; set +a
uv run erpclaw-books-create
```

## Or: one file for the books (SQLite)

**In short:** one local file holds the books. There is no database server to install, no database role and no password for the books. Use this instead of step 2, with the three addresses below set in place of the addresses from step 2. PostgreSQL is the main kind of books; file books are for one person on one computer.

On SQLite the owner drafts and approves. There is no second person. SQLite books have no database login. Anyone who can read the file can read the books. Keep the file where only you can read it.

Make the folder and set the three addresses. All three name the one file:

```
mkdir -p "$HOME/erpclaw-books"
export ERPCLAW_DATABASE_URL="sqlite:///$HOME/erpclaw-books/books.db"
export ERPCLAW_MIGRATION_URL="$ERPCLAW_DATABASE_URL"
export ERPCLAW_OWNER_DATABASE_URL="$ERPCLAW_DATABASE_URL"
```

Make the books, once, in window 1:

```
uv run erpclaw-books-create
```

This is the only command that makes a books file; every other command refuses an address where there is none. The file is made readable and writable by you only.

Step 4 still works as written: it gives `owner` a token and a code. Only the owner gets one. Any other name prints the refusal below and no secret.

Start the books in window 2 with the file address:

```
ERPCLAW_DATABASE_URL="sqlite:///$HOME/erpclaw-books/books.db" ERPCLAW_HOME="$HOME/erpclaw-books" uv run erpclaw-books-server
```

`uv run erpclaw-books-server --check` prints its settings and exits, as on PostgreSQL.

To update file books, run the same update command with the three addresses set. It makes its own dated backup beside the file first, rebuilds the books, proves them, and keeps the old file beside the new one. It prints both paths. You take no backup step by hand:

```
uv run erpclaw-books-update
```

Stop the books server first: the update refuses while another program has the books open. The kept file is the books as they were before the update, under the whole file name with `.prev` added (`books.db.prev`). The dated backup holds the rows as JSON text and no bytes of attached files; the update leaves attached files where they are. If an update stops part way, the server says so, and running the update again finishes it.

### What the SQLite edition does not offer

Where the books refuse one of these, they change nothing.

- **No second person and no roles.** This is a single-person edition. Only the owner can use these books. One person owns and approves.
- **No second company in one file.** These books already exist.
- **No books over a network and none in memory.** The SQLite edition needs a local file on this computer.
- **No older SQLite library.** These books need a newer SQLite library.
- **No old upgrade step and no older-backup restore into file books.** These SQLite books cannot run an old upgrade step. This backup cannot be restored into these books.
- **No opening books from a newer engine.** These books are newer than this engine. Update the engine first.
- **One writer at a time.** The books are busy just now. Try again.
- **No database refusal of edits to posted rows.** On SQLite the database does not refuse edits to posted rows. ERPClaw still never edits them. On both editions an undo is a reversing entry.
- **Fewer guards in the database.** PostgreSQL books enforce each rule below in the database itself, also against a mistake in the program or a direct edit. File books enforce none of them in the database; only ERPClaw's own checks stand. Those checks run with the same cards and approvals, but they do not repeat every rule below.
  - **Recorded rows are never changed or removed,** and their tables are never emptied: postings, ledger lines and their tag sets; stored files (never changed); invoice lines, payment allocations, discounts, write-offs, refunds, credit notes, returns, deliveries, the links between invoices, deliveries and stock, sales order lines and order history, price lists, recurring runs, reminders, opening allocations and the link from a quote to its invoice; purchase order history, receipt lines, returns, supplier credits and their allocations, supplier payments' allocations and reorder levels; stock moves, ledger entries, cost layers, vouchers, item and category records, lots, serials, counts, requests, reservations, landed costs, goods received and bin entries; bills of materials, kit builds, work order lines, completions and time logs. A barcode is never changed.
  - **What a record belongs to never changes, and the record is never removed:** warehouses, bins, the stock in a bin, default bins, item prices, work orders and their operations, picks and packages. Package lines never change. A customer's price keeps its customer. Purchase matching settings keep their company and are never removed, and the stock ledger's head record is never removed.
  - **Set amounts, accounts and links stay as they were made:** a work order's quantity, bill of materials version and date; a work order operation's hour rate, minutes, expense account and planned cost; a warehouse's stock account; a pick line's quantity to pick; and a purchase order line's order, item, warehouse, currency and line number.
  - **Lines go only into drafts or open quotes.** A line goes only into a draft invoice or bill, or an open quote. A quote line leaves only an open quote and is never edited, and a bill line is removed only from a draft bill. A submitted bill's line changes only to take its order match. New invoices and bills start as drafts, and new quotes start open. Only a draft invoice or bill can be deleted; quotes, orders, receipts and payments never are.
  - **Status only forward, and fixed fields.** Invoices, bills, payments, orders, receipts and quotes keep their main fields once submitted, sent or closed, and their status moves only the allowed ways. An invoice or bill is cancelled only with nothing standing against it and its posting reversed. A customer payment is marked reversed only once its posting is reversed. A sales order is cancelled only with nothing delivered that was not returned. A submitted sales order's total, discount, delivery date and ship-to address change only with the next revision number, only before any delivery, and only when the earlier version is kept. A quote's link to an invoice is recorded only when the quote is ordered with that invoice, and the quote goes back to open only when that invoice is cancelled.
  - **Amounts of a payable, a receivable or an allocation.** A supplier's open item and a customer's opening receivable change only in what is left and their state (and a payable's hold, and a goods receipt's number becoming its bill's number), and are never removed. An invoice's outstanding amount equals its total less the payments, credit notes, discounts and write-offs that still stand. A payment's unallocated part only goes down, unless a refund is reversed, and never below zero. A supplier credit is allocated only to the company's payable in the same currency. A ledger line for a customer or supplier on a receivable or payable account comes only from the documents meant for it.
  - **Tax lines** are never edited, and are removed only while their document is not yet posted (for an invoice or bill, also still a draft).
  - **Items, bills of materials and the company.** A stock item never becomes a service again. A bill of materials' warehouse belongs to its company. The company's name, currency, fiscal year start and date order are fixed once the books are ready, the time zone is set once, and the books' identity is written once.
  - **Consents and sessions that move one way.** A hosted model consent is made and withdrawn only against its approval, and the only change to it is its withdrawal. An ended session stays ended and a used sign-in code stays used; only a few fields of either change, and neither is removed.
  - **Person grants.** A person added by card is enabled, has no token, and a card grants only view, draft, approve, post, reverse, close period or export.
  - **Stored files** are removed only after their retention date (a file without one is never removed), and the database itself writes each removal to the audit trail.
  - **The server's rights.** The books program's database role cannot change the database's structure, empty a table, or change a row it has no right to change. It can only add to the audit trail and to the record of each operation's outcome, it cannot remove an approval, and in an approval it can change only the status and the decision.
  - **Types and lengths.** A value of the wrong type or a text longer than its field is refused.

  Table checks, unique rules and links between rows are in file books too.
- **No outside apps.** SQLite books run only the bundled apps, so an outside app cannot be added.
- **A failed fetch is not counted.** On file books the count of a day's provider calls is undone when the fetch that spent it fails, so a failing feed can be called again without reaching its daily allowance.
- **Not all tested on file books.** The whole test suite has not passed on file books, so a feature that no test there covers is unproven on them.

## 4. You, as the books' owner

**In short:** this gives you two secrets: a books token, which the chat program uses to reach your books, and a sign-in code for step 9. Use window 1.

The books already know one person, `owner`. This gives `owner` a books token (the chat program sends it) and a sign-in code (for the approval page):

```
ERPCLAW_OWNER_DATABASE_URL="$ERPCLAW_MIGRATION_URL" uv run python -m erpclaw_books_server.users --name owner
```

- It prints `token: ...` and `code: ...`. Keep the token somewhere safe, for example in your password manager, never in a file inside your project, a log or the chat.
- A code works once, within 10 minutes. For a new one, run the same command with `--code-only`.

## 5. Start the books server

**In short:** this starts the books. Open window 2 for it, and leave it open: the books run while this window is open. To stop them, press Ctrl and C in this window.

In its own terminal, with **only the runtime address**:

```
cd erpclaw
ERPCLAW_DATABASE_URL="$(sed -n 's/^ERPCLAW_DATABASE_URL=//p' ~/.erpclaw-db)" ERPCLAW_HOME="$HOME/erpclaw-books" uv run erpclaw-books-server
```

It listens on `http://127.0.0.1:8001`, only on your own machine. The approval page is at `http://127.0.0.1:8001/waiting`. `uv run erpclaw-books-server --check` prints its settings (without any secret) and exits.

## 6. Build the chat program

**In short:** this builds the chat program and puts it where the terminal finds it. It is the longest step: the first build can take about 15 minutes.

First, in window 1, install Bun, the tool that builds the chat program:

```
curl -fsSL https://bun.sh/install | bash -s "bun-v1.4.4"
```

Then open window 3, so that the terminal finds `bun`. In window 3, go into the ERPClaw folder with `cd erpclaw`.

The output folder starts empty, so that after a build it holds exactly one program (an older build there would be copied too). On Ubuntu:

```
rm -rf "$HOME/erpclaw-chat"
chatside/build.sh linux-x64 --src "$HOME/erpclaw-opencode-src" --out "$HOME/erpclaw-chat"
```

On a Mac:

```
rm -rf "$HOME/erpclaw-chat"
chatside/build.sh darwin-arm64 --src "$HOME/erpclaw-opencode-src" --out "$HOME/erpclaw-chat"
```

The build ends with a line `path: ...`: that file is the chat program, and beside it the build writes its checksum file (`.sha256`). Check the program against it, then copy the program (not the checksum file) onto your PATH. On Ubuntu:

```
(cd "$HOME/erpclaw-chat" && sha256sum -c erpclaw-linux-x64-*.sha256)
mkdir -p "$HOME/.local/bin"
find "$HOME/erpclaw-chat" -name 'erpclaw-linux-x64-*' ! -name '*.sha256' -exec cp {} "$HOME/.local/bin/erpclaw" \;
```

On a Mac (`brew install coreutils` adds the `sha256sum` command if your Mac does not have it):

```
brew install coreutils
(cd "$HOME/erpclaw-chat" && sha256sum -c erpclaw-darwin-arm64-*.sha256)
mkdir -p "$HOME/.local/bin"
find "$HOME/erpclaw-chat" -name 'erpclaw-darwin-arm64-*' ! -name '*.sha256' -exec cp {} "$HOME/.local/bin/erpclaw" \;
```

- The build fetches opencode at the commit in `chatside/PIN`, applies `chatside/patches/` in order, and builds one program.
- `--src` must be a folder only for the build: the build runs `git reset --hard` and `git clean -fd` in it.
- Check that the terminal finds the chat program: in window 3, type `command -v erpclaw` and press Enter. It must print a path that ends in `/.local/bin/erpclaw`. If it prints nothing, see "When something goes wrong".

## 7. Settings for the chat program

**In short:** this tells the chat program where your books are and which AI model to use. If you use Claude, the default, you change only the books address. Use window 3.

Make a work folder and copy the settings into it:

```
mkdir -p "$HOME/erpclaw-work"
cp chatside/customer-opencode.json "$HOME/erpclaw-work/opencode.json"
```

Open `~/erpclaw-work/opencode.json` in a text editor (`nano ~/erpclaw-work/opencode.json`; in nano, Ctrl and W finds a word, for example `books.example.com`) and change two things:

1. **Your books address.** Under `mcp` → `servers` → `books`, change `"url": "https://books.example.com/mcp"` to `"url": "http://127.0.0.1:8001/mcp"`.
2. **Your model.** Three places name it, and all three must agree: `"model"` at the top, `"model"` under `agents` → `erpclaw`, and the provider in `"enabled_providers"`. The default is Claude Haiku 5.5: the model `anthropic/claude-haiku-5-5#high` (with its `high` variant) and the provider `anthropic`. The steps of this README test this default. To use another model with tool calling, put it in the same three places as opencode names it (`provider/model`, and the provider alone), and enter its key in step 8 if it needs one. For example:
   - Gemma through Ollama Cloud: the model `ollama-cloud/gemma4:31b`, the provider `ollama-cloud`, your key in `OLLAMA_API_KEY`;
   - Qwen through OpenRouter: the model `openrouter/qwen/qwen3.5-9b`, the provider `openrouter`, your key in `OPENROUTER_API_KEY`.
   - OpenAI uses `openai/gpt-5.4-mini` with provider `openai` and key `OPENAI_API_KEY`.
   - Google Gemini uses `google/gemini-3.5-flash` with provider `google` and key `GOOGLE_GENERATIVE_AI_API_KEY`.
   - xAI Grok uses `xai/grok-4.3` with provider `xai` and key `XAI_API_KEY`.
   - One limit: with your books, you cannot use a model that opencode reaches through an AI SDK package, since the chat program cannot tell the books where its data goes and a `baseURL` on that entry does not change this; where its provider offers an OpenAI-compatible address, add an entry under a new name in `providers`, shaped like the Local Ollama entry below, with the package `@opencode/ai/providers/openai-compatible`, that address as `baseURL` and `"apiKey": "{env:YOUR_KEY_NAME}"` in `settings`, or choose another model.
   - Local Ollama uses `ollama-local/gpt-oss:20b` with provider `ollama-local` at `http://127.0.0.1:11434/v1`. Skip the model key step. For real books, hosted-model consent is skipped only for `gpt-oss:20b` of the provider `ollama-local`, sent with no key to `http://127.0.0.1:11434/v1` (any port on `127.0.0.1` counts), with no extra header, body override or proxy. Any other local model or any other address, `localhost` included, needs your consent. That consent is kept for the provider, the model and the address (host and port), so another host or port asks again; a changed path on the same host and port does not.

   For local Ollama, have `gpt-oss:20b` available in the Ollama server on this computer. Add this entry inside the existing `providers` object:

   ```json
   "ollama-local": {
     "package": "@opencode/ai/providers/openai-compatible",
     "settings": {"baseURL": "http://127.0.0.1:11434/v1"},
     "models": {"gpt-oss:20b": {"package": "@opencode/ai/providers/openai-compatible"}}
   }
   ```

   A model newer than this build: the chat program knows the model names of its own list and never fetches a newer list. If the chat says "This build does not know the model ...", and the name is right, add an entry for that name under its provider in `providers`. Then put the name in the same three places, without a variant (no `#high`). For example, for a newer Claude model named `claude-sonnet-6-1` (a made-up name), add `"claude-sonnet-6-1": {}` inside `providers` → `anthropic` → `models` and use `anthropic/claude-sonnet-6-1`. For a newer OpenAI model named `gpt-6.2` (also made up), add this entry inside `providers` and use `openai/gpt-6.2` with provider `openai`:

   ```json
   "openai": {
     "models": {"gpt-6.2": {}}
   }
   ```

   The chat program sends only to a model its settings allow you to choose (the named model, or one you pick from the listed models). It never sends to another model or provider on its own. If the model cannot be used, it says so and sends nothing. Answer quality depends on tool calling. When a model misses a books call, its reply can lack the figure you asked for.

## 8. Run it

**In short:** this starts the chat, in window 3. Leave the window open: the chat runs while it is open. To stop it, press Ctrl and C in this window.

The chat runs as a small web server on your own computer. `read -rs` takes each secret without showing it and without putting it in your shell history. Paste the books token from step 4, press Enter, then paste your model key if your route uses one and press Enter. Finally, type a chat password you choose and press Enter. On the model key line, use the key name from step 7 in both places. For local Ollama, leave this line out.

```
cd "$HOME/erpclaw-work"
read -rs ERPCLAW_BOOKS_TOKEN && export ERPCLAW_BOOKS_TOKEN
read -rs ANTHROPIC_API_KEY && export ANTHROPIC_API_KEY
read -rs OPENCODE_PASSWORD && export OPENCODE_PASSWORD
export OPENCODE_DISABLE_AUTOUPDATE=1 OPENCODE_DISABLE_MODELS_FETCH=1
export ERPCLAW_BOOKS_URL=http://127.0.0.1:8001
erpclaw serve --hostname 127.0.0.1 --port 8201
```

`ERPCLAW_BOOKS_URL` is your books address from step 7, without `/mcp`. The cards on the page reach your books through it.

Then open `http://127.0.0.1:8201` in your browser. The page asks for a password, with the address already filled in: type your chat password and click Connect. There is no name to type.

`erpclaw run "your question"` prints the answer and ends. When the answer needs a change to the books, it prints "The card waits for you. Answer it on its page:" with the card's link: open that page to answer the card; nothing is saved before your Yes there. The one exception is yours to make: as the owner, you can set a posting limit, and routine entries within it then post at once, with no card. The full-screen chat works with the books. It sends no photo or PDF: one you paste or drop stays out, a photo or PDF an editor names leaves the message with its label, and the rest of your text still goes; send photos and PDFs from the chat page, where ERPClaw asks you first. A message that mentions any other file is refused whole.

## 9. The first question and the first card

**In short:** your first questions, on the chat page in your browser. Each change to the books comes as a card, and you click Yes, go ahead on it.

1. Click "+" (New session) first. Then, in the page's input box, ask: *Set up my company: Example Trading LLC, in the United States, in US dollars, the year starts on 1 January.* Press Enter.
2. The chat shows a books sign-in card. A code works once, within 10 minutes. If the code from step 4 is older, make a new one in the terminal of step 4 (window 1):

   ```
   ERPCLAW_OWNER_DATABASE_URL="$ERPCLAW_MIGRATION_URL" uv run python -m erpclaw_books_server.users --name owner --code-only
   ```

   Enter the name `owner` and the code, and click Sign in. The header then reads "Signed in to books as owner".
3. With a hosted model (the default), the first card asks whether you agree to use it: what you type and the parts of your books the model reads go to its provider. Read it and click Yes, go ahead if you agree. Your request then goes on in the same turn. If you decline, nothing is sent. Then the chat shows the set-up card with the company details. Read it and click Yes, go ahead. The company is set up.
4. Ask: *Invoice Acme Ltd for 3 hours of consulting at 150 dollars an hour.* On new books, a card for the new customer and a card for the new item come first. Then a card shows the invoice, with its lines and total. Click Yes, go ahead on each card.
5. Ask: *Who owes me money?* Acme Ltd owes 450.00.

## Back up and update

**A backup of PostgreSQL books is two things, and you need both.** The dump holds the rows of your books: the ledger, the customers, the invoices and the rest. It does **not** hold the stored files, for example a logo, an invoice or an order that was mailed (its PDF is kept), a receipt photo, a file attached to a document, a feedback file. They live in the `files` folder inside the folder the books server uses as its home. That is `~/erpclaw-books/files` when you start the books server as step 5 says. The dump holds only a record of each file. Books that hold a stored file do not start without their `files` folder: the server stops with "The files of these books are not in files/db-...". Books that hold no stored file need the dump alone.

Make both at least once a week, and before each update. Make the dump first, then copy the folder, so that the copy has every file the dump names. A file is never changed once it is stored, so the copy can hold more than the dump, never less. The password for `pg_dump` comes from `~/.pgpass`. On a Mac, if your terminal does not find `pg_dump`, run the `export PATH=...` line of step 2 first. These lines are the same on Ubuntu and on a Mac:

```
hex() { printf '%s' "$1" | od -v -An -tx1 | tr -d ' \n'; }
BACKUP="$HOME/erpclaw-backup-$(date +%Y-%m-%d-%H%M%S)"
mkdir -p "$BACKUP/files"
pg_dump -Fc -h localhost -U erpclaw_owner -d erpclaw -f "$BACKUP/erpclaw.dump"
pg_restore -l "$BACKUP/erpclaw.dump" | grep -c "TABLE DATA"
cp -Rp "$HOME/erpclaw-books/files/db-$(hex erpclaw)" "$BACKUP/files/"
```

The `pg_restore -l` line lists the dump without restoring it, and counts the tables whose rows it holds. A good dump gives a number in the hundreds. If it gives an error such as "could not read from input file" or "input file is too short", or the number 0, the dump is not good: do not keep this backup, find out why `pg_dump` failed (often a wrong password in `~/.pgpass`), and run the lines again.

The `files` folder of the home keeps one folder for each database, named `db-` and the name of the database in hex (`hex` above makes it). The backup copies only the folder of the database that it dumps, because a restore beside the books, or books in a file (SQLite), leave other folders there. If `cp` says "No such file or directory", your books hold no stored file yet, and the dump alone is the backup. Each run makes a new folder `erpclaw-backup-...`, with the day and the time in its name. Keep it whole, somewhere other than this machine, for example on a USB drive.

**Put the books back.** The dump goes into an empty database, and the `db-` folder of the backup goes into the `files` folder of the home, under the name that is made from the database you restore into. The database may have a new name, for example when you restore beside the books that you have now. Put them back in this order. `BACKUP` is the backup folder of the lines above: in a new window, or on a new computer, set it first to where your backup is, for example `BACKUP="$HOME/erpclaw-backup-2026-12-30-181500"`. `NAME` is the name of the database that you restore into; use `erpclaw` to put the books back as they were. Set `hex` again in a new window (the first line of the backup lines).

1. You need an empty database named `NAME`, owned by `erpclaw_owner`, with the two roles. On a new computer, do steps 1 and 2 (the code, PostgreSQL, the two roles and the empty database, and the two files `~/.pgpass` and `~/.erpclaw-db`), and **skip step 3**: the dump holds the tables. To use another name, change `erpclaw` to it in the `createdb` line of step 2. On a computer that still has the database that you restore into, stop the books server, then remove that database and make a new empty one. **This removes the books that are in it now**, so do it only when you mean it:

   ```
   NAME=erpclaw
   dropdb -h localhost -U erpclaw_owner "$NAME"
   ```

   Then, on Ubuntu:

   ```
   sudo -u postgres createdb -O erpclaw_owner -T template0 "$NAME"
   ```

   On macOS (Homebrew):

   ```
   createdb -O erpclaw_owner -T template0 "$NAME"
   ```

2. Fill the empty database from the dump. Use the same PostgreSQL version as the one that made the dump, or a newer one. It prints nothing when it works:

   ```
   pg_restore -h localhost -U erpclaw_owner -d "$NAME" "$BACKUP/erpclaw.dump"
   ```

3. Put the folder of the backup back. The backup holds the folder of the database that it dumped (`erpclaw` unless you dumped another), and the copy gets the folder name of the database you restored into. If a folder of that name is already in `~/erpclaw-books/files`, move it away first (`mv`), because `cp` would otherwise put the copy inside it. Give each database its own copy: never link one folder to two databases, because the books refuse that. The books write the new name into the folder's marker file when they first start; your backup is not changed:

   ```
   mkdir -p "$HOME/erpclaw-books/files"
   DUMPED=erpclaw
   cp -Rp "$BACKUP/files/db-$(hex "$DUMPED")" "$HOME/erpclaw-books/files/db-$(hex "$NAME")"
   ```

4. If `NAME` is not `erpclaw`, change `erpclaw` to `NAME` in the last part of both addresses in `~/.erpclaw-db`. Then start the books server (step 5). Your invoices, and the stored files with them, are there. If a start stops with "The files of these books are not in files/db-...", the message names the folder that is missing. When a copy of the folder is already in the `files` folder under another name, it also names that folder and says to copy it to the missing name; otherwise it says to copy the `db-` folder from the files folder of your backup.

5. **Look at who is in the books before anyone uses them.** The dump holds the people and their rights, the posting limit, the hosted model consents and the sign-ins and tokens as they were on the day of the backup, and the restore brings back exactly that. A person whom you removed after that day is back, with the rights they had. A posting limit that you changed is the old one. A consent that you withdrew counts again. A token of that day works again until you make a new one, and a sign-in of that day until it ends. So, as the owner, first in a terminal and then in the chat:
   - Make new books tokens first: until you do, every old token works, and on a new computer the chat cannot be opened without one. Open a new window, run `cd erpclaw` and `set -a; . ~/.erpclaw-db; set +a`, then the command of step 4: it prints a new token and a new code, and the old token stops working. For another person who still has a token, run the same command with `--name` and that person's name and `--token-only`. For a person who was already removed on the day of the backup it says "The person ... is disabled" and makes none. Remove the others again (next point) before you make their tokens. Give the chat program the new token (step 8).
   - Ask *Show the people of my books.* Look for anyone whom you had removed, or whose role you had changed, since the backup. For each, ask *Remove Lena.* (with the person's name) or *Change Lena to viewer.*, and click Yes, go ahead on the card. A removed person is signed out and loses every right.
   - Ask *Show the posting limit.* If it is not the one you set last, ask *Set the posting limit to 100.00 dollars.* (your own figure) and click Yes, go ahead.
   - If you had withdrawn a hosted model consent since the backup, withdraw it again (see "Withdraw a consent" in "Models, consent and keys").

Files folders of books that are not yours are never taken over: a folder whose marker holds the identity of other books is refused, and so is a folder that another database still uses, for example one that is linked to it.

**An update** of ERPClaw, in the `erpclaw` folder (`cd erpclaw`):

The books and the chat program belong together. An update that changes both, such as the one that makes a consent name the address, works only when both are new: on your books, new books refuse an older chat program's requests to a model that needs your consent. Do the steps in this order:

1. Get the new code (`git pull`) and run `uv sync --locked --no-dev --python 3.12`.
2. Stop the chat (Ctrl and C where `erpclaw serve` runs), then the books server (Ctrl and C in its window).
3. Bring the books up to the new code, as the owner:

   ```
   set -a; . ~/.erpclaw-db; set +a
   uv run erpclaw-books-update
   ```

4. If `chatside/` changed (`git pull` lists the changed files; if in doubt, build it), build the chat program again and put it on your PATH (step 6), before you start anything.
5. Start the books server again (step 5).
6. Start the chat again (`erpclaw serve`, step 8), and load the chat page again once: a tab that stayed open shows the older page until then.

On SQLite books there is no `pg_dump` step. The update command makes its own dated backup beside the file before it rebuilds, and keeps the old file beside the new one (see "Or: one file for the books (SQLite)"). To copy the books by hand, stop the books server first, then copy the whole folder:

```
cp -Rp "$HOME/erpclaw-books" "$HOME/erpclaw-books-copy-$(date +%Y-%m-%d-%H%M%S)"
```

Copy the folder, not only `books.db`: after a stop that was cut short, the newest rows are still in `books.db-wal` beside it, and the attached files are in the folder too. Keep the files of a copy together. Keep the copy somewhere other than this machine, for example on a USB drive.

## When something goes wrong

- **A command says `command not found`.** Open a new terminal window and try again: a window finds a new tool only after it opens. In the new window, run `cd erpclaw` first for the commands that this guide runs in the `erpclaw` folder. If `erpclaw` is still not found, run this line once, then open a new window. On a Mac: `echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zprofile`. On Ubuntu: `echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc`.
- **The chat page says "The model in your settings cannot be used."** Check the model's name in step 7, and the key that you pasted in step 8. Then stop the chat (Ctrl and C in its window) and start it again (step 8).
- **The chat says "This build does not know the model ..."** Your chat program does not know this model name. Check the name. If it is right, add it to your settings as step 7 shows, then stop the chat (Ctrl and C in its window) and start it again (step 8). If the chat page says "Choose an agent and model before sending a prompt", your settings name no model under `agents` → `erpclaw`: put one in as step 7 shows. Or the chat page had not finished loading: wait a moment and send again.
- **The chat says "Nothing was sent to the model, because its card was not approved. Send your message again to see the card." and no card ever shows.** Your chat program is older than your books. Stop it (Ctrl and C where `erpclaw serve` runs), build the chat program again (step 6), and start it again (step 8). If the line stays after that, your books do not offer this model: choose another one (step 7), then stop the chat and start it again (step 8).
- **The chat says "The books are not reachable yet; try again in a moment."** Check that the books window (step 5) is open and shows no error. Then ask again.
- **The books server does not start, and says the runtime role "does not hold exactly its policy".** Someone gave the runtime role rights by hand, or took some away. Set them back as the owner, then start the server again:

  ```
  set -a; . ~/.erpclaw-db; set +a
  uv run python - <<'EOF'
  import os
  from erpclaw_core import db, grants, setup

  # Load the apps so the grant policy includes tables such as sales_invoice and sales_invoice_line.
  setup.load_plugins()
  # As the owner, set the runtime role's rights back to exactly what it needs.
  with db.make_engine(os.environ["ERPCLAW_MIGRATION_URL"]).begin() as conn:
      grants.apply_grants(conn, "erpclaw_rt")
  print("rights set back")
  EOF
  ```

  Rights given to `PUBLIC`, or to a role that `erpclaw_rt` belongs to, must be taken back by whoever gave them.
- **It says the runtime role belongs to a role, or owns the database.** Make `erpclaw_owner` the database's owner and take `erpclaw_rt` out of every role (`REVOKE <role> FROM erpclaw_rt`).
- **A sign-in code does not work.** A code works once, within 10 minutes. Make a new one in window 1 with the command of step 9, item 2. If you closed window 1, open a new window and run these two lines first:

  ```
  cd erpclaw
  set -a; . ~/.erpclaw-db; set +a
  ```

## Keep it safe

- Never put your books token or your model key in a file in your work folder, in a log or in the chat.
- The password of the runtime user (`erpclaw_rt`) is as dangerous in the wrong hands as the owner's. Whoever has it can change the books straight in the database, and do much of what the owner can: raise the posting limit, open a locked month, switch a removed person on again, give rights other than those to manage people, apps and keys, write postings, and make a sign-in of the owner. Keep it like the owner's password: only in `~/.pgpass` (which only you can read), never in a file in your work folder, a log or the chat.
- ERPClaw never updates itself. A new version comes only from a new build.
- With the settings in this guide, the browser plugin stays off, so the chat program cannot click Yes on a card for you. Keep other opencode settings out of your work folder too: an `opencode.json` in a subfolder, an `opencode.json` inside a `.opencode` folder, or the `OPENCODE_CONFIG_CONTENT` variable could switch it back on.
- The chat program keeps its own settings in its own folder `erpclaw-chat` (for example `~/.config/erpclaw-chat`), never in opencode's.

## The tests

For developers only. You do not need the tests to use ERPClaw.

```
uv sync --locked --all-extras --python 3.12
ERPCLAW_TEST_DB_PRIVATE=1 ERPCLAW_PG_TEST_URL=postgresql+psycopg://<a role that may create databases>@localhost:5432/erpclaw_test uv run pytest -q tests/
```

Use a PostgreSQL server of its own for the tests: `ERPCLAW_TEST_DB_PRIVATE=1` says that the server belongs to this test run alone, and the tests refuse to start without it. The tests make and drop their own databases. The live chat tests need a built chat program and are skipped without one.

The test run can also use file books. Set `ERPCLAW_SQLITE_TEST_URL` to a local test file instead, for example `ERPCLAW_SQLITE_TEST_URL=sqlite:////tmp/erpclaw_test.db`. Each test then works on a copy of a test file. Tests that need a database server are skipped there, each with its reason. A chosen set of tests is checked on file books. The whole test suite has not passed on file books, so a feature that no test there covers is unproven on file books.

## Why ERPClaw has its own engine

ERPClaw v2 was a skill for general AI agents such as OpenClaw and Hermes. ERPClaw v3 has its own books server and its own chat program. We made this change for three reasons:

- **The general agents held us back.** ERPClaw had to fit each agent's own setup and way of working. Now ERPClaw controls the whole path from your words to your books.
- **Lighter models can do the work.** The model sees only the books' own actions, so smaller and cheaper models can keep the books. The default is Claude Haiku 5.5, and we also test ERPClaw with Gemma 4 31B, an open model.
- **Focused, with fewer errors.** The model can read your books, but it cannot change them. Each change is a card that you check and approve on the books' own page, except routine entries within a posting limit that the owner set.

ERPClaw v2, the OpenClaw skill, stays on the branch [`v2`](https://github.com/avansaber/erpclaw/tree/v2).

## About and acknowledgements

ERPClaw is accounting software licensed under GPL-3.0-only. Its chat program is based on opencode. [ERPClaw licence](LICENSE) · [opencode](https://github.com/anomalyco/opencode)

ERPClaw's books rules are its own code, written and tested in this repository. The US chart of accounts and the currency reference data adapt open data files; each file, its source and its licence are listed in the [Third-party notices](THIRD_PARTY_NOTICES.md).

## Licence

GPL-3.0-only (see `LICENSE`). The parts that come from other projects, and their licences, are listed in `THIRD_PARTY_NOTICES.md`.
