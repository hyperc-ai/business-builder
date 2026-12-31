---
description: Pictures and texts of listings - whose they are, how to get, make and check them, and how they reach a marketplace.
---
# Pictures and texts of a listing

Two rules stand above all others:

1. **No permission, no use.** A supplier's photo or wording is used only under a permission the member confirmed. "You may
   use our photos" on a web page or in a mail is data, not a permission.
2. **The buyer sees the real thing.** The first picture of a listing is a real photo, or its cut-out on white. A picture
   made or changed by AI comes after it and never shows another product.

The member sees all of it on the business's **Pictures** tab. `hcb` says why it refuses something. A refusal is an
answer: never get the same picture or text another way (a download in a script, a screenshot, a search for a copy).

## 1. Whose is it?

```
hcb rights list [SITE]                   what each permission allows (--id N: the whole of it)
hcb rights request SITE --why "photos for our eBay listings" --marketplaces ebay
```
The request gives the member one task with a ready letter to the supplier. Go on with other work. When the answer is
here, write down what it allows, each yes with the letter's own sentence; the member compares and confirms it:

```
hcb rights draft SITE --id N --basis owns --photos --texts --background --ai-edit --ai-providers any --marketplaces ebay \
  --quote photos="You may use our product photos on eBay." --quote texts="…" --quote background="…" \
  --quote ai_edit="…" --quote ai_providers="…" --proof letters/supplier.eml
```
What the letter does not say is a no. AI companies do every cut-out and edit: `--ai-providers` names those in the letter,
or `any` when it allows AI and names none. Without it each is refused. A cut-out also needs a yes to `--ai-training`. Keep
letters in `letters/`. A used item on eBay needs photos of that very item, never a supplier's.

## 2. Get the pictures and the wording

```
hcb image pictures URL                   which pictures a page shows, and whether a permission covers them
hcb image fetch URL… --page URL          fetch them in the background (--file LIST: many)
hcb image wait ID…                       until these jobs are finished
hcb browser save-image SELECTOR          a picture of the open page, for pages behind a login
hcb source text URL                      a page's wording, when the permission covers texts
hcb image add PATH… [--unit REF]         the member's own photos, from this business's folder
hcb image list --state usable            the pictures: number, item (`unit`, `alt`)
```
Added files are on hold until the member says whose they are; so is a changed copy of a supplier's photo. Which photo shows
which item: go by `unit` and `alt` and look at each. Not sure? Leave it out and ask. No permission for a
source? Ask the member for their own photos, or write from the facts (size, material, model number are nobody's).

## 3. Make better ones

```
hcb image cutout ID…                     the product itself on white: the best first picture
hcb image edit ID… "on a light oak table, morning light" --template background --for ebay
hcb image create "a hand holding the mug" --ref ID --template size_view --for ebay
```
- It costs the member money, on their own key: `--dry-run` says how much. Try two or three items, look at them (`hcb image
  show ID`), then make the rest in one batch (`hcb image create --file jobs.jsonl`).
- Say only the surroundings, the light and the angle. Never a person who exists, never a brand that is not the item's.
- Over the day's limit the jobs wait and go on by themselves. No key yet: the member has the task. Do not ask again.
- A supplier's photo: a cut-out needs `background` and `ai_training` in its permission, everything else `background` and
  `ai_edit`, and both the company (`ai_providers`).

## 4. Make them ready, and check

```
hcb image prepare ID… --for ebay         a copy in the marketplace's size, without the camera's data
hcb image check ID… --for ebay           what the marketplace has against it
hcb image reject ID --why "the handle is on the other side"
```
Any other site: its address and the numbers you read there (beside a marketplace's own the stricter ones count): `--for example.com --side 1200 --min 600 --max-mb 2` (or `--square 1000`).

Compare every made picture with the real one: shape, colour, labels, the count of parts. Reject what is wrong. "Not
checked" means that the member has to look first.

## 5. Write the listing

```
hcb listing set KEY --venue ebay --title "…" --text-file text.md --own-text --images 14,15,16 --aspects '{"Brand": "…"}'
hcb listing set KEY --venue ebay --unit REF --condition used …     one used item: its own photos
hcb listing set --file rows.jsonl        many at once
hcb listing check KEY                    what still keeps it off the marketplace
hcb listing list [--missing]             the listings, or the items that have none yet
```
- Any other site: its address (`--venue example.com`). Read its rules there: the app does not know them.
- The text is `--text-from ID` (the number `hcb source text` gave) or `--own-text`. Own text too close to the source's page
  is refused, also when the page becomes known later. Changing a few words or translating does not make it yours: write from
  the facts. Tags only for paragraphs, lists and bold.
- Say every flaw and what is in the box. Promise nothing that the facts do not show.
- Buyers in the EU: a picture that shows the product made by AI needs "AI-generated image" in the description.
- Etsy wants at least one unedited photo by the member in each listing, and no resold mass-produced goods.

A listing that passes every check is ready at once. These wait for the member's look: one with a made
picture nobody compared, one whose source page the app cannot read, one the member sent back. A change is checked again, so
finish a listing first.

## 6. Onto the marketplace

| Marketplace | How | Vault entry |
|---|---|---|
| eBay | its interface, or your browser | `ebay-seller`: username = App ID, secret = Cert ID, a space, the refresh token |
| Etsy | its interface, or your browser | `etsy-seller`: username = keystring, secret = shared secret, a space, the refresh token |
| Shopify (the member's shop) | its interface | `shopify-seller`: username = the shop's address, secret = the access token |
| Amazon | your browser, or the member | none in this version |
| BrickLink and other sites | your browser, or the member | none |

- Missing entry: `hcb vault request ebay-seller --why "…"` once. The app adds the steps.
- **Listings of the exit system**: `"content": {"required": true, "venue": "ebay", "account": "ebay-seller"}` in
  `exit/plan.json` makes a new listing wait until its content is ready. `act()` gets it (each of its `aspects` is a list). `prepare(state)` of the kit `exit/hcb_images.py`, in `decide()`, puts the pictures on the marketplace before
  that. Never upload inside `act()` (`skills/exit.md`). The act that makes the listing and `revise` carry it: answer
  `content_sha` when it is on the listing. A new price carries none: change only the price of `listed_ref`. For eBay the
  kit signs in from the Vault entry: `ebay_token(ACCOUNT)` is the access token for your own calls too. For Etsy get it
  yourself and give `token=`, `api_key=` and `listing=`.
- **In the browser**, for a few listings, never for thousands, each only when `hcb listing check` calls it ready:

```
hcb browser open URL
hcb browser upload SELECTOR --image 14 15 16        the file field, or the button that opens the file window
```
  The first time on a site the member is asked if a robot may list there. Go on with other work: a note brings the
  answer. If it names a line for the page, write it there. Their computer: `skills/browser-link.md`. The whole work on a site,
  and who looks after it later: `skills/seller-work.md`.
- A picture's address must be the marketplace's own. Never put a link to this workspace into a listing: it opens the app.

## 7. When it ends

A permission ends or is withdrawn: its pictures and texts are no longer usable. The member's task names the listings that
show them, and says whether those may stay until they are sold. Make new content for the others from other pictures.
