# HyperC Business Builder, community edition

**Robots that run small businesses on your own computer.** Describe what you can buy and where you can sell it.
Business Builder looks for gaps in market data, reconstructs past opportunities and uses that history to propose trades.
You decide whether to spend money.

[**Download**](https://github.com/hyperc-ai/business-builder/releases) for Linux, Windows and Mac ·
[Install](#install) · [The hypothesis](#the-void-alpha-hypothesis) · [Your own models](#your-own-models) ·
[What leaves your computer](#what-leaves-your-computer) ·
[Build it yourself](community/README.md)

![A new business in the app: the robot is not started, the engine on this computer is chosen, and what was spent so far](images/business.png)

This is the same app HyperC hosts for its members, in a window of its own. The app, its database, the robots and their files are on
your computer.

- **Bring your own models.** Four steps connect your ChatGPT plan, your Claude plan (in Anthropic's own Claude Code) or a DeepSeek key.
  The app checks that a model can do the work. OpenAI, Anthropic and OpenRouter keys work too, and so does a model on your computer
  with Ollama, LM Studio or vLLM. Use them beside HyperC's models, or instead of them.
- **Your model writes, Kintsugi scores.** Your model writes the programs that collect data, the menus of what could be bought, and their
  inputs. Kintsugi 7 scores each menu on your computer. That is the default, with or without an account.
- **Works without an account.** Business Builder ships with **Kintsugi 7**, a pre-trained, open-weights PARML model
  with about 10 million parameters across two networks. It runs on your computer and picks what to buy and how much.
  With a HyperC account you can also use HyperC's models and choose its P34 engine.
- **Robots that can sign in, and sign up.** The app can read a code from your mailbox, use "Sign in with …" and authenticator codes.
  An agent can open an account on a website for you, after your yes for that website ([below](#accounts-on-websites)).
- **You decide about money.** The robots ask before they buy, unless you turn on autopilot. For your own models set a daily limit
  first: there is none until you do.
- **Open source**, under the Apache License 2.0.

This is an early version. It can spend real money and run programs on your computer. Please read
[What robots can reach on your computer](#what-robots-can-reach-on-your-computer) before you install it.

## How it works

1. **Define.** You say what the business buys and sells, or take a ready market from the Market Store.
2. **Discover and collect.** Robots find sources, write the programs that collect the data, and ask you what they cannot know.
3. **Choose.** In each round the app lists what could be bought now, and picks what to buy and how much: with Kintsugi 7 on your
   computer, or with HyperC's P34 if you choose it.
4. **Decide.** You get a proposal with its costs and risks. You place it, or let the app do it within your limits.
5. **Learn.** Results come back, and the next round starts from them.

## The Void Alpha Hypothesis

A profitable trade can go unnoticed when the information needed to recognize it is missing, unreliable or scattered
across sources. We call this the **Void Alpha Hypothesis**.

Suppose a supplier lists a case of 12 filters under a part number, while a marketplace lists individual filters by
brand and model. Matching the two listings reveals a possible trade. Whether it pays depends on how many filters
you can sell, how quickly they sell and what you spend on fees, shipping and unsold stock.

To evaluate a trade like this, Business Builder asks three questions.

1. **What could you have bought?** A purchase log leaves out offers you passed on. The robots search old listings,
   quotes and other records to reconstruct the choices available at each decision, including quantities and prices.
   Some offers may have left no trace.
2. **Which offers are comparable?** The robots describe each offer with features available at the time and group
   economically equivalent items, such as the same filter sold under different names. The rules of the trade
   (the *instrument*) specify how a case becomes individual units, what costs apply and when to write off unsold stock.
3. **What would each choice have earned?** The robots use later sales and costs to estimate what you might have
   earned on offers you passed up. They distinguish those estimates from actual results. Net profit can be positive,
   negative or zero. When the evidence is too thin to estimate a result, the offer stays in the table with its profit
   left blank. **A blank means unknown. Zero means break-even.**

### How Kintsugi and P34 choose trades

The history can still be biased. If you bought only the filters you expected to sell quickly, your sales records
tell you much more about those filters than about the ones you passed over.

Business Builder gives the history and today's offers to a pre-trained tabular model. It estimates how much each trade could
earn or lose at different quantities. We call this approach **profit-as-regression machine learning (PARML)**. The model uses the
full set of recorded choices, including those with unknown outcomes, to calibrate itself to your market.

The answer is a **portfolio** of trades, with a quantity for each selection and an estimate of total profit.
It can also be to buy nothing. Even a portfolio with a positive forecast can lose money.

There are two ways to get it:

- **Kintsugi 7, on your computer.** It is free, needs no account and sends your tables nowhere. This repository includes
  both sets of weights ([v40](community/hcb_community/kintsugi/weights/v40.safetensors) and
  [v41](community/hcb_community/kintsugi/weights/v41.safetensors)) and their
  [checksums](community/hcb_community/kintsugi/weights/config.json).
  So far HyperC has tested it only on simulated markets. Its forecasts can be wrong. The only outcomes it knows are those in your
  tables: it works out none that are missing. It knows no spending limit, so check what it proposes before you pay. A small history takes seconds and
  about half a gigabyte of memory. A large one can take minutes and up to half of the computer's memory. On another computer the answer can differ a little.
- **P34, at HyperC.** With a HyperC account you can choose it in Settings. It also works out the outcomes that nobody recorded.
  Business Builder then sends it the history and today's offers, and HyperC charges your account.

## What you need

- Linux (x64), Windows 10 or 11 (x64), or a Mac with an Apple chip and macOS 14 or newer
- at least 20 GB of free disk space. The app takes a few GB, and it stops adding businesses, then robots, when the disk gets full
- an internet connection
- a HyperC account, or your own access to a language model ([below](#your-own-models))

Robots work only while the computer is on, awake and connected. The app keeps the computer awake while robots work, if you leave that
switch on in its menu. A closed laptop still sleeps.

## Install

Take the file for your system from the [releases](https://github.com/hyperc-ai/business-builder/releases).

The installers are not signed yet, so your system warns you. Check the file first, in one of two ways. If the check fails, do not open
the file.

- Open a terminal in the folder with the file and type `sha256sum <file>` on Linux, `shasum -a 256 <file>` on a Mac, or
  `Get-FileHash <file>` in Windows PowerShell. The long number must be the one beside the file's name in `SHA256SUMS` on the release
  page.
- Ask GitHub for the proof that it was built from the source in this repository:
  `gh attestation verify <file> --repo hyperc-ai/business-builder`. This needs the [GitHub CLI](https://cli.github.com).

**Linux.** The app can lock its robots into a closed space, where they cannot see your own files. On Ubuntu 24.04 and newer this works
only with the `.deb`, so take that one on Debian and Ubuntu:

```
sudo apt install ./HyperC-Business-Builder-<version>-linux-amd64.deb
```

Elsewhere take the `.AppImage`, make it executable and start it:

```
chmod +x HyperC-Business-Builder-<version>-linux-x86_64.AppImage
./HyperC-Business-Builder-<version>-linux-x86_64.AppImage
```

**Windows.** Open the `.exe`. If Windows says that it protected your PC, choose **More info**, then **Run anyway**. It installs for
your user only and asks for no administrator.

**Mac.** Open the `.dmg` and drag the app to Applications. The first start is refused. Open **System Settings, Privacy & Security**,
find the message about the app and choose **Open Anyway**.

## Releases and updates

| | What it is | How often |
|---|---|---|
| **Stable** | a preview that held up, chosen by a person. Take this one if there is one | about every week |
| **Preview** | the newest version. Its main part, the app HyperC hosts, ran there for at least a day without a new error. The desktop part is tested automatically | at most once a day |

A version is a date: `2026.1228.1` is the first one made on 28 December 2026. GitHub builds the installers from the source in this
repository, and every one is started and tested before it is published. The Mac version is tested on GitHub's machines only: if
you try it, please tell us how it went.

The app tells you when a newer version is out, and when the one you have was withdrawn, as long as **Tell me about new versions** is on
in its menu. Who has a stable version hears of stable ones only, unless theirs was withdrawn and no other stable one is newer. It never downloads or installs anything before you say so.

On Windows and Linux, press **Update now** in that message, or choose **Check for a new version** in the app's menu. The app downloads the
new version while you go on working, compares it with the checksum published in `SHA256SUMS`, and refuses a file that is not the same.
Then press **Install and restart**: the robots stop, the new version takes the old one's place, and the app opens again. With the `.deb`
your system asks for your password. Your businesses stay. Versions up to 2026.1228.4 have no such button and, because
of a fault, never tell you of a new version: download a newer one yourself once.

On a Mac, or if you like to do it yourself, download the newer version and install it over the old one. The Windows installer closes the
app and stops its robots first; with the `.deb` an open app offers to restart; on a Mac, and with an AppImage, quit the app before you
replace it.

Make a copy of your two folders ([below](#where-things-are-and-how-to-remove-the-app)) before you update to a preview.

## The first start

![The first screen: with a HyperC account, or without one](images/first-screen.png)

The app asks how you want to work, what your robots should think with, what picks the trades, and what may be sent to HyperC.

- **With a HyperC account.** Press **Sign in with HyperC** and finish in your browser. Where the app says that this is not available
  yet, make a key on your HyperC dashboard and paste it. Robots can use HyperC's models, you can choose HyperC's engine (P34), and
  the Market Store is open to you. HyperC charges what you use to your account.
- **Without an account.** Robots use your ChatGPT or Claude plan, a key of your own, or a model on your computer. Kintsugi 7 picks
  what to buy and how much. From the Market Store only the open markets work, by their id. HyperC's data sources are not there. You
  can sign in later, and your businesses stay.

Robots open web pages in a browser of their own. It is not part of the installer: the app offers to download it (about 120 MB).
They can also use the Chrome or Edge you have ([below](#let-robots-use-your-chrome-or-edge)).

You can change all of this later. **Settings, HyperC connection** shows whether you are connected and as whom. There you can sign in
again, use another account, replace the key, or sign out. When a key ends, the robots wait and the app tells you.

### Let robots use your Chrome or Edge

Some sites refuse the robots' own browser, and only an installed one can upload files from the business's folder. In **Settings, Installed browser** you can let robots work in
Google Chrome, Microsoft Edge, Brave or Chromium, for all businesses or only for some. It is off until you turn it on.

- A window opens on your screen, and you can watch. Robots click, type into forms, and upload files from the business's folder and the
  documents you had made for it. The console lists every file and the site it went to. Downloads go to `downloads` in the business's folder.
- The window has a separate profile for each business. Robots do not see your own tabs, passwords or sign-ins, and you sign in to the sites they need.
- To work in the window yourself, press **Take control** in the business's **Browser** tab first, and **Give back to the robot** when you are done.
- If a site does not let you sign in there, press **Sign in without the robot**. The page opens again in a window that no robot is connected to. Sign in
  and give it back. Robots leave CAPTCHAs to you. Only a cloud browser can solve them, if you
  choose one and switch that on in Settings.
- You can close the window. It opens again when a robot needs it, or when you open the business's **Browser** tab.

Sites can still notice that a program drives the browser, and some do not allow it: read their terms. A web page can try to talk a robot into
uploading something, so leave out businesses whose files must stay on your computer. The browser has to be installed the usual way: one from Snap or
Flatpak does not work.

## Your own models

![The steps to your own models: ChatGPT plan, Claude plan or DeepSeek](images/setup.png)

**Set up my models** on the first screen, or **Set up step by step** under **Models**, leads you through four steps: choose, connect,
check, ready. You choose your ChatGPT plan, your Claude plan or DeepSeek. The app then asks the model four short questions.
Robots do not work with a model that fails them. For a Claude plan it checks only that Claude Code is installed and signed in, and
without a HyperC account it asks for the second model that the supervisor and the Business chat need.

![The Models page: a model server on this computer was found](images/models.png)

Under **Models** you can also add OpenAI, Anthropic, OpenRouter, DeepSeek, Ollama, LM Studio, vLLM, or any server with an
OpenAI-compatible address, and use them beside HyperC's models or instead of them. Press **Test** before you give a model to the
robots: the app tries what a robot needs, and does not give a model work it failed at.

- **ChatGPT plan.** Press **Continue with ChatGPT** and allow the app on OpenAI's page. Robots then use GPT-6.2 Sol unless you choose
  another model. What they do counts toward your plan's limits.
- **Claude plan.** The app installs Anthropic's Claude Code, and you sign in inside that program. The app never sees your sign-in.
  Robots then use the newest Sonnet of your plan. Anthropic's [terms](https://www.anthropic.com/legal/consumer-terms) apply: plans
  are meant for ordinary individual use, and robots run unattended. The Business chat and the short calls between the robots' steps
  cannot use a Claude plan and need a second model. Claude Code is not offered on Windows yet.
- **DeepSeek.** Paste a key from your DeepSeek account and, if you want, set a daily limit in dollars. The app knows DeepSeek's prices for
  its Flash model.
- The provider bills you for a key. **There is no daily limit until you set one**, in these steps or under **Models**. The app can count and limit only what it knows
  the price of. For most providers you enter the prices yourself; until then the cost shows as $0. Set a limit at the provider too.
- The Business chat and HyperC Bot's deep mode use the model your robots use. If your robots work in Claude Code, the chat needs a second
  model. It uses HyperC's, which costs credits, only after you allow it. HyperC Bot's quick answers use HyperC's models when you are
  signed in.
- A robot needs a model that can use tools and has room for a long task: 64,000 tokens or more. Small local models often fail at
  this.
- If Ollama or LM Studio runs on your computer, the app finds it and offers it. It says so when a model's context is set too small, and
  how to make it larger.
- When a model you gave to the robots stops working, they wait. They never move to HyperC's paid models by themselves.
- Keys are kept encrypted on your computer, and robots cannot ask the app for them. Without a closed space (below) a robot could
  still read them from the disk, because what opens them lies beside them. A robot that works in Claude Code can read that program's
  sign-in, and one that works in Codex can read Codex's.

## Accounts on websites

Many websites mail a code, or offer "Sign in with …". Under **Passwords & Keys** you can save a mailbox (with an app password), a phone
number, an authenticator, and the steps of a sign-in. The app reads the code and types it. The robot does not get it.

When a task says that an account is needed, you can press **Let the agent do this for me**. You see the exact web address first, and say
which details the agent may use there. The app types them. Tax numbers, birth date, home address, ID and documents are never ticked at
first, and nothing of them is typed in the first minute after your yes. You can stop the agent at any time. What was already sent to
the website cannot be taken back. Contracts, signatures, payments and photos of yourself stay yours to do. There is no such button for
banks, payment services and government sites.

**This is new. It was tested on made-up websites only, never on a real one.** Try it first where a failed sign-up does no harm. Some
websites do not allow programs to sign up: check their rules, because they may close the account. **Company details & documents** are
kept encrypted on your computer. Where robots have no closed space ([below](#what-robots-can-reach-on-your-computer)), a robot that
ignores its rules could still read them. The app says so before you enter anything.

## What leaves your computer

One switch, **Help HyperC improve trading models**, is **off** until you turn it on, on the first screens or later in Settings. When it is
on, the app sends HyperC all of this:

- business descriptions
- the code robots wrote to collect data, prepare it and watch your orders, with its instructions and how often it runs, without the data
- robots' conversations, with what you told them. Your Business chat and HyperC Bot are never sent
- market figures: which markets you run, with the names of your own; when you add, start, pause, publish or delete a business, when it
  begins to collect data or to buy, and once a day that it runs; and every hour the totals of each market (businesses, trades, capital,
  profit)
- trades on other members' markets: the member whose market it is gets, through HyperC and without your name, the day of each finished
  trade, the money in it, and the quantity, prices and result of each item, also for trades that finished before you turned this on. You
  can turn it off for each business
- your agents' ideas for the product: the text and later comments, with the name, market and stage of the business it is about
- problems with P34, when it keeps failing or a robot asks HyperC to look at a calculation: the error, what P34 answered, the size of the
  request, the business's name, market and state, the titles of your open questions about it, and the robot's notes

HyperC uses the descriptions, code and conversations to train and improve its models, and may publish those models. People at HyperC who
work on them can read them. HyperC does not sell or publish these three. The app first removes saved passwords and keys, e-mail addresses
and folder names. **It cannot find everything**: names of people and companies can remain. You can see an example before you agree. Each
item waits 24 hours, and you can read it and remove it. It goes without your name or account. The conversations of an agent that opens an account, or that looks
after your listings and answers buyers, are never sent, and your saved company details are taken out of everything else. What ChatGPT or Claude made is not sent,
because the terms of OpenAI and Anthropic restrict training other companies' models on what their models write.

The others go at once, and with your account when you are signed in. When you are not, market events and ideas still go, with a fixed number
of the installation, and ideas also with the e-mail address and name you gave in Support. The totals of a market can be shown on its card in
the Market Store, also when you are the only one who runs it, and HyperC uses them to set prices. When you turn the switch off, HyperC is
asked to delete the totals. The record of which markets you ran and when stays, and so do ideas and reports that were sent. Trades
that were shared with other members stay until you press **Forget my shared trades** on the business's Settings tab.

HyperC keeps descriptions, code and conversations for one year at most, and you can have what was sent deleted before. HyperC moves it to a storage server, and
deleting it there can take a few days. Copies in backups can stay longer, and what a model has already learned from it cannot be taken back. HyperC does not keep your internet address with the data, but its web
server's log has the address and the time for about two weeks.

The rest depends on what you use:

| To | What | When |
|---|---|---|
| HyperC | requests without your name that ask whether sign-in and the store are available | without an account: when the app starts, and now and then after |
| HyperC | questions about your account: balance, plan, models, market updates | with an account: about once a minute while the app is open |
| HyperC | the business's name and what waits for you, to send you an e-mail | with an account, by itself, unless you turn off the e-mails on the Positions page |
| HyperC | the prompts and answers of robots, with whatever business data is in them | when a robot uses one of HyperC's models |
| HyperC | the business's options and past results | when P34 works out what is worth doing, only while you have chosen HyperC's engine |
| HyperC | the descriptions, code and conversations you chose to send, under a random number | only if you turned it on, 24 hours after each item was made |
| HyperC | a sample of the business's items with their names, prices, sales and results | by itself after P34 has checked the business's data, only while you have chosen HyperC's engine |
| HyperC | rows of a table in the business's folder | when a robot asks P34 for a forecast from it, only while you have chosen HyperC's engine |
| HyperC | new columns for the business's past options, and the robot's notes on them | when a robot asks P34 whether they help, only while you have chosen HyperC's engine |
| HyperC | your message, the page's address and a picture of the page, unless you uncheck it | when you press **Send feedback** |
| HyperC | what you look for, buy, publish or write to support | when you use the store, support and other HyperC services |
| GitHub | a request for the list of releases. It says nothing about you or the app; GitHub sees your internet address | a minute after each start and then once a day, unless you turn off **Tell me about new versions** in the app's menu; and when you ask for a new version or install one |
| GitHub | a request for the new version and its checksum. GitHub sees your internet address and which version you get | when you press **Update now** |
| your model provider | the prompts and answers of robots and of the Business chat | when they use your own model or your ChatGPT plan. Your HyperC key is never sent there |
| websites | what any visitor sends, from your own internet address, and what robots type into forms. Pictures for your listings, on sites where you allowed it. Other files too, if you let robots use an installed browser | when robots collect data or work on a site. One of these sites, t5market.com, is HyperC's |
| websites | the details and documents you allowed for that website | when an agent opens an account for you there |
| your mail provider | your address and app password, to read codes | when a sign-in or a sign-up needs a code from a mailbox you saved |
| OpenRouter | a product's picture and the words for the new one | when you have pictures for a listing made with your OpenRouter key |
| the maker of the installed browser (Google, Microsoft or Brave) | what that browser sends by itself, such as checks for updates and for dangerous sites. They see your internet address | only if you let robots use an installed browser, while its window is open |
| Microsoft (Bing) | the words a robot searches for | when a robot searches the web without HyperC's search |
| jsDelivr | a download | when you open the terminal in the app |
| the makers of Codex, Claude Code or Grok | a download, your sign-in, and then the prompts of those robots | only if you sign in to one of these agents in the app |
| Browser Use or HyperC | the pages robots work on | only if you choose a cloud browser in Settings |
| Microsoft (Playwright) | a download | when you install the robots' browser |

With a local model and no account, the prompts and answers stay on your computer. Web searches, visits to websites and the check for new
versions still go out.

## What robots can reach on your computer

Robots write and run programs. That is how they do their work, and it is the biggest difference to the hosted app, where each
member has a separate machine. Settings says which of these is true for you, under **This computer**.

| System | What a robot can reach |
|---|---|
| Linux with a closed space | The businesses' folder and the programs it needs. The rest of your home folder is hidden, and so are the app's keys. System files can be read, not changed. |
| Linux without one, for example the `.AppImage` on Ubuntu 24.04 | **Everything your user account can read and change** |
| Windows | **Everything your user account can read and change** |
| Mac | **Everything your user account can read and change**, except what macOS itself asks you about |

On all systems robots can use your internet connection, and reach other devices in your network.

**The Business chat and HyperC Bot's deep mode** need such a closed space. Windows and Mac have none, and some Linux systems have none that
works. There both are off until you turn them on, at your own risk. Their programs can then read, change and delete your files, use
programs and accounts you are signed in to, and reach the internet and your network. The app tells them to ask before big changes, but
nothing can stop them. Keep a backup. You can turn them off in Settings.

If there is no closed space on your system and you keep private files on the computer, make a separate user account for Business
Builder and run it there. A web page can contain text that tries to give a robot orders, so do not give the app access to accounts or
amounts you could not stand to lose.

Whoever can use your account on this computer can use the app. It has no password of its own.

## What the hosted app has and this one does not

- robots that go on when your computer is off
- opening your app from another computer or a phone, and sharing it with other people
- hosting a service for a group, and calling one
- HyperC's data gateway (its scrapers), until HyperC offers it to apps outside its own machines. Robots collect data with your own
  connection
- achievements, and help from HyperC's staff inside your app
- on Windows and Mac: HyperC Bot's own Chrome

HyperC has no copy of your businesses that you could get back. **Back up the two folders named below.** Without the first one your keys cannot be
read again.

## Where things are, and how to remove the app

| Folder in your home folder | What is in it |
|---|---|
| `.hyperc-business` | the database, your encrypted keys, logs, the robots' browser, the fits made on this computer |
| `hyperc-business` | your businesses: data, programs and results of the robots |

1. If you sent data to HyperC and want it deleted, press **Turn off and delete what was sent** in Settings first, while you are signed in,
   and wait until Settings no longer says that HyperC has not confirmed it. Without the app's folder nobody can ask for that.
   If the button is not there, turn the switch off. For trades shared with other members, also press **Forget my shared trades** on the
   Settings tab of each business on another member's market.
2. Sign out in the app. This removes the key the sign-in made. A key you pasted yourself stays valid until you delete it on your
   HyperC dashboard.
3. Turn off **Start when I log in** in the app's menu if you turned it on, then choose **Quit and stop robots**.
4. Remove the program. Windows: Settings, Apps. Mac: move it from Applications to the Trash. Debian and Ubuntu:
   `sudo apt remove hyperc-business-builder`. AppImage: delete the file.
5. Your businesses are still there. To delete them too, for good, delete the two folders above.
6. What is left is small, except on Linux with the AppImage, which keeps a copy of the app's parts (about 2 GB), and a new version that you
   downloaded and did not install (600 to 800 MB; with the AppImage a hidden file beside it, `.HyperC-Business-Builder-….AppImage`):
   - Linux: `~/.config/hyperc-business-builder` and `~/.local/share/hyperc-business-builder`
   - Windows: `%APPDATA%\HyperC Business Builder`
   - Mac: `~/Library/Application Support/HyperC Business Builder`

## Help, source and licence

Questions and problems: open an issue here, or write to support@hyperc.com. For security problems read [SECURITY.md](SECURITY.md).

[community/README.md](community/README.md) says how to run the app from source, test it and build the installers.
[CONTRIBUTING.md](CONTRIBUTING.md) says where changes go.

| Folder | What is in it |
|---|---|
| `bizbuilder/` | the app, the same code HyperC runs for its members. Changed only by releases |
| `community/` | what makes it run on your computer: the desktop window, sign-in, your own models, Kintsugi and the engine around it, the Windows layer, the installers |

The code is under the [Apache License 2.0](LICENSE). [NOTICE](NOTICE) lists the work of others in it. HyperC's name, logo and
services are not part of that licence. Using HyperC's services is subject to HyperC's terms.
