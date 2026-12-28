# HyperC Business Builder, community edition

**Robots that run small businesses on your own computer.** Describe what you can buy and where you can sell it.
Business Builder looks for gaps in market data, reconstructs past opportunities and uses that history to propose trades.
You decide whether to spend money.

[**Download**](https://github.com/hyperc-ai/business-builder/releases) for Linux, Windows and Mac ·
[Install](#install) · [The hypothesis](#the-void-alpha-hypothesis) · [Your own models](#your-own-models) ·
[What leaves your computer](#what-leaves-your-computer) ·
[Build it yourself](community/README.md)

![A new business in the app: the robot waits for an answer, and what was spent so far](images/business.png)

This is the same app HyperC hosts for its members, in a window of its own. The app, its database, the robots and their files are on
your computer.

- **Bring your own models.** OpenAI, Anthropic, OpenRouter, DeepSeek, or a model on your computer with Ollama, LM Studio or vLLM.
  Use them beside HyperC's models, or instead of them.
- **Works without an account.** With a HyperC account the robots can also use HyperC's models, and its engine P34 that chooses what
  to buy and how much.
- **You decide about money.** The robots ask before they buy, unless you turn on autopilot. For your own models set a daily limit
  first: there is none until you do.
- **Open source**, under the Apache License 2.0.

This is an early version. It can spend real money and run programs on your computer. Please read
[What robots can reach on your computer](#what-robots-can-reach-on-your-computer) before you install it.

## How it works

1. **Define.** You say what the business buys and sells, or take a ready market from the Market Store.
2. **Discover and collect.** Robots find sources, write the programs that collect the data, and ask you what they cannot know.
3. **Choose.** In each round the app lists what could be bought now. With a HyperC account, P34 picks what to buy and how much.
   Without one, a simple model on your computer scores each option by itself.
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

### How P34 chooses trades

The history can still be biased. If you bought only the filters you expected to sell quickly, your sales records
tell you much more about those filters than about the ones you passed over.

With a HyperC account, Business Builder sends the history and today's offers to P34. P34 uses a pre-trained tabular
model to estimate how much each trade could earn or lose at different quantities. We call this approach
**profit-as-regression machine learning (PARML)**. P34 uses the full set of recorded choices, including those with
unknown outcomes, to calibrate the model to your market.

P34 proposes a **portfolio** of trades, with a quantity for each selection and an estimate of total profit.
It can also recommend buying nothing. Even a portfolio with a positive forecast can lose money.

Without a HyperC account, a simpler local model scores each offer independently.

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
in its menu. Who has a stable version hears of stable ones only. It never installs anything by itself.

To update, download the newer version and install it over the old one. Your businesses stay. On Linux with the `.deb`, an open app
offers to restart. On Windows the installer closes the app and stops its robots first. On a Mac, and with an AppImage, quit the app
before you replace it. Make a copy of your two folders
([below](#where-things-are-and-how-to-remove-the-app)) before you update to a preview.

## The first start

![The first screen: with a HyperC account, or without one](images/first-screen.png)

The app asks how you want to work, and then what may be sent to HyperC.

- **With a HyperC account.** Press **Sign in with HyperC** and finish in your browser. Where the app says that this is not available
  yet, make a key on your HyperC dashboard and paste it. Robots can use HyperC's models, HyperC's engine (P34) chooses what to buy
  and how much, and the Market Store is open to you. HyperC charges what you use to your account.
- **Without an account.** Robots use models of your own. From the Market Store only the open markets work, by their id. There is no
  P34: a simple model on your computer scores each option by itself. It does not weigh them against each other or fit them to your
  money, so its choices are much rougher. HyperC's data sources are not there. You can sign in later, and your businesses stay.

Robots open web pages in a browser of their own. It is not part of the installer: the app offers to download it (about 120 MB).

You can change all of this later. **Settings, HyperC connection** shows whether you are connected and as whom. There you can sign in
again, use another account, replace the key, or sign out. When a key ends, the robots wait and the app tells you.

## Your own models

![The Models page: a model server on this computer was found](images/models.png)

Under **Models** you can add OpenAI, Anthropic, OpenRouter, DeepSeek, Ollama, LM Studio, vLLM, or any server with an
OpenAI-compatible address, and use them beside HyperC's models or instead of them. Press **Test** before you give a model to the
robots: the app tries what a robot needs, and does not give a model work it failed at.

- The provider bills you. **There is no daily limit until you set one** under **Models**. The app can count and limit only what it knows
  the price of. For most providers you enter the prices yourself; until then the cost shows as $0. Set a limit at the provider too.
- HyperC Bot and the Business chat always use HyperC's models, and HyperC charges them to your account.
- A robot needs a model that can use tools and has room for a long task: 64,000 tokens or more. Small local models often fail at
  this.
- If Ollama or LM Studio runs on your computer, the app finds it and offers it. It says so when a model's context is set too small, and
  how to make it larger.
- When a model you gave to the robots stops working, they wait. They never move to HyperC's paid models by themselves.
- Keys are kept encrypted on your computer, and robots cannot ask the app for them. Without a closed space (below) a robot could
  still read them from the disk, because what opens them lies beside them.

## What leaves your computer

Three switches are **off** until you turn them on, on the first screens or later in Settings:

- market figures: which markets you run, when you add, pause or delete one, and, every hour, the totals of each (trades, capital,
  profit). A new business on another member's market also shares the results of its finished trades with that member
- robots' ideas for the product: the text, with the name, market and stage of the business it is about
- repeated failures of P34: the error, the business's name and market, and the robot's notes

The rest depends on what you use:

| To | What | When |
|---|---|---|
| HyperC | a request without your name that asks whether sign-in is available | without an account: when the app starts, and now and then after |
| HyperC | questions about your account: balance, plan, models, market updates | with an account: about once a minute while the app is open |
| HyperC | the business's name and what waits for you, to send you an e-mail | with an account, by itself, unless you turn off the e-mails on the Positions page |
| HyperC | the prompts and answers of robots, with whatever business data is in them | when a robot uses one of HyperC's models |
| HyperC | the business's options and past results | when P34 works out what is worth doing |
| HyperC | a sample of the business's items with their names, prices, sales and results | by itself after P34 has checked the business's data, with a HyperC account |
| HyperC | rows of a table in the business's folder | when a robot asks P34 for a forecast from it, with a HyperC account |
| HyperC | new columns for the business's past options, and the robot's notes on them | when a robot asks P34 whether they help, with a HyperC account |
| HyperC | your message, the page's address and a picture of the page, unless you uncheck it | when you press **Send feedback** |
| HyperC | what you look for, buy, publish or write to support | when you use the store, support and other HyperC services |
| GitHub | a request for the list of releases. It says nothing about you or the app; GitHub sees your internet address | a minute after each start and then once a day, unless you turn off **Tell me about new versions** in the app's menu |
| your model provider | the prompts and answers of robots | when a robot uses your own model. Your HyperC key is never sent there |
| websites | what any visitor sends, from your own internet address | when robots collect data or work on a site |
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
- on Windows and Mac, and on Linux without a closed space: the Business chat and the deep mode of HyperC Bot. They work only in a closed
  space
- on Windows and Mac: HyperC Bot's own Chrome

HyperC does not have a copy of your businesses. **Back up the two folders named below.** Without the first one your keys cannot be
read again.

## Where things are, and how to remove the app

| Folder in your home folder | What is in it |
|---|---|
| `.hyperc-business` | the database, your encrypted keys, logs, the robots' browser |
| `hyperc-business` | your businesses: data, programs and results of the robots |

1. Sign out in the app. This removes the key the sign-in made. A key you pasted yourself stays valid until you delete it on your
   HyperC dashboard.
2. Turn off **Start when I log in** in the app's menu if you turned it on, then choose **Quit and stop robots**.
3. Remove the program. Windows: Settings, Apps. Mac: move it from Applications to the Trash. Debian and Ubuntu:
   `sudo apt remove hyperc-business-builder`. AppImage: delete the file.
4. Your businesses are still there. To delete them too, for good, delete the two folders above.
5. What is left is small, except on Linux with the AppImage, which keeps a copy of the app's parts (over 1 GB):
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
| `community/` | what makes it run on your computer: the desktop window, sign-in, your own models, the Windows layer, the installers |

The code is under the [Apache License 2.0](LICENSE). [NOTICE](NOTICE) lists the work of others in it. HyperC's name, logo and
services are not part of that licence. Using HyperC's services is subject to HyperC's terms.
