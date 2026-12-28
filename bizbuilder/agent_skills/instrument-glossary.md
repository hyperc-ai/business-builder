---
description: The P34 instrument glossary - one definition per term of the instrument and its authoring guide (notation, opening bases, every buy arrangement B, sell arrangement S and policy family F, the operations, close rules, deployment terms and observations); hcb instrument define TERM prints one.
---
<!-- hcb:instrument-glossary (bizbuilder/data/instrument/glossary.txt, verbatim — tools/instrument_skill.py writes this file; never edit it) -->

# P34 instrument authoring glossary

## Construction and notation

P34 — The decision model for which the instrument defines an executable opportunity and how its outcome is measured.
instrument — One executable policy for an opening commitment, the actions that follow and its final settlement.
market brief — The source of facts about the asset or service, counterparties, venues, prices and constraints.
F — Policy family that fixes the opening base, leg sequence, operations, close rule and cash accounting.
B — Buy arrangement specifying how the operator obtains or funds the input, including later cover for a short.
S — Sell arrangement specifying the buyer or payer, pricing rule and venue, including the opening sale for a short.
index — A zero-based row number local to F, B or S, so B0 and S0 refer to different items.
base — The kind of position opened by acquiring an asset, funding an attempt or balance, or accepting a cover obligation.
role — The counterparty or channel on the side named by the arrangement.
price — The rule that determines what is paid or received on the named side.
scope — The venue or set of venues on the named side and, for a sale, its relation to the buy venues.
role-price-scope — The three parts of an arrangement ID, optionally followed by a suffix that distinguishes what is acquired.
suffix — An extra ID component that distinguishes two arrangements with the same role, price and scope.
buy filter — The family condition a buy arrangement must satisfy, applied to its role, price or B index.
sell filter — The family condition a sell arrangement must satisfy, applied to its role, price or S index.
O — Ordinary purchase filter accepting every B index except 16, 17, 18 and 19.
U — Unit-sale filter accepting every S index except 21–24, 28, 32–34 and 36–37.
+ — In a side filter, the arrangement must meet both conditions.
/ — In a side filter, any listed alternative qualifies. In a bracketed heading, the slash separates leg sequence from cash return.
> — Between operation names, perform the left step before the right step. In q > 0, it means strictly greater than.
≥ — Includes the boundary value, so H_days ≥ 0 permits same-day closeout.
[leg sequence / cash return] — A heading that assigns both the execution order and settlement basis to every family row beneath it until the next heading.
leg_sequence — The order of economic commitments, such as buying before resale or collecting proceeds before buying cover.
operations — The actions the operator takes, in the order shown for the family.
close_rule — The event or cutoff that ends an open position and determines when to apply its fallback.
cash_return — The rule for attributing receipts, costs, refunds and residual value to the original commitment.
H — The final horizon measured from the opening commitment, expressed in calendar days by H_days.
opening unit — The item, lot, attempt, funded block or obligation whose multiples are counted by q.
opening commitment — The first binding outlay, allocation of funds, sale or promise that starts the position and its clock.
payer — The party whose payment creates revenue for this position.
exit — The sale, redemption, expiry, settlement or cover that releases the position or discharges its obligation.
deadline — The latest time permitted for a specified entry, delivery, payment or closeout.
costs — Amounts the position incurs for acquisition, financing, operation, fulfillment or settlement.
residual on failure — The specified value or liability left when a sale, award, delivery or other intended outcome fails.
unbound — The brief supplies no value for this term, so the amount remains unspecified.
deployment term — A quantity, rate, time or market observation attached to a route without creating another structural route.
venue — A market, platform or bilateral channel through which a trade takes place.
leg — One economic step in a position, such as the initial purchase, a resale or a replacement purchase.
route — A permitted combination of one policy family, one buy arrangement and one sell arrangement.
finite number — A numeric value with a definite magnitude, excluding infinity and missing or undefined values.
integer — A whole-number count, used for the number of inputs, units per pack or auction relists.

## Opening bases

long.asset — Pay for an asset, input lot or right first, then sell, use, transform or redeem it.
long.attempt — Commit money, work or a deposit to an attempt and account for its cost even if it earns nothing.
long.account — Commit a separately tracked balance, reuse it across trades and settle it once.
short.cover — Receive proceeds first, then purchase cover, replace inventory or fulfill the promised delivery.

## Buy arrangements (B)

B0 market_spot-spot-one — Buy from an executable spot ask on one market.
B1 supplier-posted_fixed-one — Buy from one supplier channel at its posted price for the specified quantity.
B2 supplier-posted_fixed-multiple — Compare posted prices across several supplier venues and buy eligible stock without double-counting shared offers.
B3 paid_traffic-posted_fixed-one-seller_lead — Use one paid channel to find a seller, then buy the item at its posted price.
B4 market_spot-posted_fixed-one — Accept a seller's fixed-price listing on one spot marketplace.
B5 rights_holder-negotiated-one — Negotiate the purchase of a right directly with its holder through one channel.
B6 service_provider-contract_rate-one — Procure service or capacity from a provider at a contract rate through one channel.
B7 rights_holder-contract_rate-one — Buy a right or claim from its holder at the agreed contract rate through one channel.
B8 dealer-firm_quote-one — Buy from a dealer against a firm quote for a specified size and time on one channel.
B9 supplier-firm_quote-one — Buy from a supplier against a firm quote for a specified size and time on one channel.
B10 market_spot-book_sweep-one — Fill a purchase across successive executable ask levels in one order book.
B11 market_spot-spot-multiple — Buy at executable spot asks across multiple eligible markets.
B12 dealer-price_discovery-multiple — Request and compare dealer quotes across several venues under a preset price-discovery rule.
B13 market_spot-limit_order-one — Place a buy limit on one spot market and pay only for the quantity filled.
B14 direct_seller-negotiated-one — Negotiate a purchase directly with the owner through one channel.
B15 auction_market-auction-one — Bid for supply on one auction venue and acquire the units awarded.
B16 rights_holder-by_leg-one — Buy an exercise right from one rights holder, paying the premium upfront and the strike only on exercise.
B17 paid_traffic-posted_fixed-one-media_placement — Buy one media placement at a fixed price, incurring its cost even if it produces no payable results.
B18 own_operations-internal_cost-internal — Commit the operator's own work or production cost internally.
B19 market_spot-by_leg-one — Cover one liability on a single spot market, using distinct target, protective and final buy-in price rules.
B20 rights_holder-posted_fixed-one — Buy a right directly from its holder at a posted price through one channel.
B21 service_provider-contract_rate-multiple — Procure qualifying service or capacity from multiple provider venues at contracted rates.
B22 service_provider-posted_fixed-one — Buy a service or capacity block at a posted price through one provider channel.
B23 carrier-posted_fixed-one — Book freight at the carrier's posted price through one channel.
B24 service_provider-metered_tariff-one — Buy metered service from one provider at its tariff, including any applicable base charge.
B25 dealer-posted_fixed-one — Buy dealer inventory at its posted price through one channel.
B26 dealer-negotiated-one — Negotiate the purchase price of dealer inventory through one channel.
B27 direct_seller-posted_fixed-one — Buy directly from the owner at a posted price through one channel.

## Sell arrangements (S)

S0 market_spot-spot-same_as_buy — Sell to an executable spot bid on the same market used to buy.
S1 retail_marketplace-posted_fixed-same_as_buy — List at a fixed retail ask on the marketplace where the stock was bought.
S2 retail_marketplace-posted_fixed-different_from_buy — List at a fixed retail ask on a marketplace outside the buying venue set.
S3 retail_marketplace-posted_fixed-multiple — List stock at fixed retail asks across multiple selling venues, allocating each sold unit once.
S4 market_spot-limit_order-same_as_buy — Post a sell limit on the same spot market used to buy.
S5 market_spot-by_leg-same_as_buy — Use a target limit and a protective market sale on the buying market, canceling the opposite instruction on filled units.
S6 market_spot-triggered_spot-same_as_buy — Release a spot sale on the buying market when a preset trigger fires, taking the bid then available.
S7 dealer-firm_quote-different_from_buy — Sell to a dealer outside the buying venue set against a firm quote for a stated size and time.
S8 consignment-posted_fixed-different_from_buy — Place stock with a separate consignment outlet at a fixed ask and collect its remittance on sale.
S9 retail_marketplace-formula-different_from_buy — List on another retail marketplace at an ask computed from a preset pricing formula.
S10 retail_marketplace-schedule-different_from_buy — List on another retail marketplace at an ask that changes on a preset schedule.
S11 retail_marketplace-by_leg-different_from_buy — Sell on another retail marketplace using different pricing rules for different selling legs.
S12 retail_then_dealer-by_leg-multiple — Sell retail first and send leftovers to a dealer through a separate channel under its own pricing rule.
S13 auction_market-auction-different_from_buy — Auction the item on a different marketplace and collect the price of a paid award.
S14 retail_marketplace-price_discovery-different_from_buy — Test or revise retail asks on a different marketplace under a preset discovery rule.
S15 retail_marketplace-negotiated-different_from_buy — Negotiate with retail buyers on a different marketplace and accept qualifying offers.
S16 paid_traffic-posted_fixed-different_from_buy — Reach buyers through a separate paid campaign and offer the item at a fixed price.
S17 direct_buyer-posted_fixed-different_from_buy — Sell directly to a customer outside the buying channel at a fixed posted price.
S18 paid_traffic-price_discovery-different_from_buy — Reach buyers through a separate paid campaign and test or revise the selling price.
S19 direct_buyer-negotiated-different_from_buy — Negotiate the selling price directly with a customer outside the buying channel.
S20 direct_buyer-contract_rate-different_from_buy — Supply a direct customer on a different channel at the agreed contract rate.
S21 direct_buyer-metered_tariff-different_from_buy — Bill a direct customer outside the buying channel according to actual metered usage.
S22 rental_channel-by_leg-multiple — Earn rent through a rental channel and dispose of the asset through the terminal outlet under its own price rule.
S23 licensee-contract_rate-different_from_buy — Grant rights to a licensee outside the buying channel and collect the contracted rate.
S24 subscriber-schedule-different_from_buy — Sell subscriber access on a separate channel under a scheduled or tiered price.
S25 market_spot-spot-different_from_buy — Sell to an executable spot bid on a market outside the buying venue set.
S26 dealer-contract_rate-different_from_buy — Deliver qualifying units to a dealer outside the buying venue set at a contracted rate.
S27 market_spot-book_sweep-different_from_buy — Fill the sale across successive executable bid levels on a different market.
S28 issuer-redemption_rate-contract_settlement — Tender an eligible unit or set to the issuer and receive its contractual redemption amount.
S29 market_spot-spot-multiple — Sell to executable spot bids across multiple approved selling venues.
S30 market_spot-spot-one_of_buy_venues — Sell into spot bids on one venue belonging to the multi-venue buying set.
S31 dealer-firm_quote-same_as_buy — Accept a dealer's firm bid on the same venue used to buy.
S32 sponsor-contingent_fee-contract_settlement — Collect a contractual sponsor fee only for an accepted qualifying conversion or delivery.
S33 service_and_resale-by_leg-multiple — Collect a client service fee and separate resale proceeds from buyers of recovered material.
S34 direct_buyer-contingent_fee-contract_settlement — Collect a contractual fee from a direct client when the agreed outcome is accepted.
S35 direct_buyer-contract_rate-contract_settlement — Collect the contracted rate directly from the customer under the settlement agreement.
S36 subscriber-contract_rate-contract_settlement — Collect contracted access or service fees from the subscriber under the settlement agreement.
S37 clearing_client-contingent_fee-contract_settlement — Earn the clearing client's contractual fee when the qualifying settlement completes.
S38 dealer-negotiated-different_from_buy — Negotiate a sale to a dealer outside the buying venue set.
S39 direct_buyer-firm_quote-different_from_buy — Accept a direct customer's time-limited firm quote outside the buying channel.
S40 direct_buyer-formula-different_from_buy — Sell directly to a customer outside the buying channel at a price determined by an agreed formula.

## Counterparties and channels

market_spot — A market where units can be bought or sold against available quotes.
supplier — A source of inventory, components or batches, such as a distributor.
dealer — A counterparty that buys or sells on its own account and may quote for a specified block.
auction_market — A venue that allocates goods to bidders under an auction rule.
direct_seller — The owner from whom the operator buys the item directly.
paid_traffic — A paid channel for finding sellers, acquiring customers or buying audience access, depending on the arrangement.
rights_holder — The owner offering a transferable claim, license, reservation or exercise right.
service_provider — A business supplying service time, capacity or contractual cover.
carrier — The operator selling transportation for a shipment or route.
own_operations — The operator's own costed labor or production activity used as the input.
retail_marketplace — A venue where the operator lists goods for retail customers.
consignment — An intermediary sells on the operator's behalf and remits the proceeds.
retail_then_dealer — Retail customers get the first selling window and a designated dealer gets the unsold balance.
direct_buyer — An end customer or client purchasing directly from the operator.
rental_channel — An outlet that places an owned asset with users who pay for temporary use.
licensee — A counterparty paying for specified permission to use rights or content.
subscriber — A customer paying for access or service over a defined period or tier.
sponsor — A program or advertiser paying for an accepted referral, audience delivery or other qualifying activity.
issuer — The party that pays to redeem an eligible unit or completed set.
service_and_resale — A service client pays for the job and independent buyers pay for recovered goods.
clearing_client — A party that pays a fee for arranging and completing settlement of obligations.

## Pricing mechanisms

spot — Take the executable ask when buying or bid when selling, at the relevant time and quantity.
posted_fixed — Accept a posted purchase price or offer a fixed selling price for the quoted unit or lot.
auction — The auction's rules determine whether a bid wins and what price the winner pays.
price_discovery — Request, test or revise quotes or asks under a preset rule to establish a tradable price.
negotiated — The parties agree a price through offers and counteroffers subject to the acceptance rule.
limit_order — Buy at the limit or lower, or sell at the limit or higher, for as much as actually fills.
firm_quote — A counterparty commits to a price for a stated quantity and validity interval.
book_sweep — Fill across successive available order-book levels, using the actual price at each level.
contract_rate — The agreement fixes what is paid for each accepted unit, job or period.
metered_tariff — The bill follows measured usage at a specified rate and may include a fixed base charge.
internal_cost — Record the actual cost of internally committed work, bidding or production.
by_leg — Different legs of one arrangement use different price rules, such as a premium followed by a strike.
triggered_spot — A preset trigger releases a sale into the spot bids available at that time.
formula — Calculate the selling price from a stated reference or rule, such as a benchmark plus an adjustment.
schedule — Change the price according to a preset calendar, age ladder or tier schedule.
redemption_rate — The issuer pays its stated amount for each unit or complete set accepted for redemption.
contingent_fee — The payer owes a fee only when a specified result occurs and meets the acceptance terms.

## Venue scopes

one — Use one designated buying venue or bilateral channel, which can contain several sellers.
multiple — Use several venues on the named side, counting shared stock or mirrored offers only once.
internal — Commit the operator's own work or budget without purchasing on an external venue.
same_as_buy — Sell on the venue used to buy, which requires an external buying venue.
different_from_buy — Sell through a venue outside the set of buying venues.
one_of_buy_venues — Sell on one member of the set of multiple buying venues.
contract_settlement — Receive payment from the designated contractual payer under the agreement's settlement terms.

## Arrangement suffixes

seller_lead — The ad identifies a seller, and the executable purchase is the seller's item offer.
media_placement — The purchased input is the ad placement itself, with cost incurred regardless of downstream results.

## Compound side filters

market_spot+by_leg — A spot-market counterparty with separate price rules for different legs.
retail_marketplace+by_leg — A retail marketplace with a different price rule for each selling leg.
paid_traffic+posted_fixed — Buyers reached through paid traffic are offered a fixed posted price.
paid_traffic+price_discovery — Buyers reached through paid traffic are offered prices revised under a testing rule.
spot/posted_fixed/firm_quote — Accept a spot quote, a posted fixed price or a firm counterparty quote.
spot/firm_quote — Accept a spot quote or a firm counterparty quote.
contract_rate/firm_quote — Accept a contract rate or a firm counterparty quote.
firm_quote/contract_rate — Accept a firm counterparty quote or a contract rate.
spot/firm_quote/contract_rate — Accept a spot quote, a firm counterparty quote or a contract rate.

## Numeric buy filters

16 — B16 requires buying an exercise right from a rights holder.
17 — B17 requires paying for a media placement.
18 — B18 requires committing internal work or production cost.
19 — B19 requires using different cover-price rules for the same spot-market liability.

## Policy families (F) · long.asset

F0 timed_sale — Hold the purchased unit until H, sell into available bids, and value anything left under the residual rule.
F1 fixed_ask_resale — Buy inventory and offer it at a fixed price through H, deducting each paid order from the same stock.
F2 profit_target — Post a sell limit at a preset gain over entry, then sell any remainder into available bids at H.
F3 bracket_sale — Set both a profit target and a stop on purchased units, canceling the opposite instruction for each fill.
F4 trailing_exit — Track the highest eligible bid after purchase and sell on a preset decline from that high or at H.
F5 calendar_release — Buy before a scheduled selling window and offer the stock only while that window is open.
F6 staged_sale — Sell predefined fractions of the holding on scheduled dates and offer the balance at the cutoff.
F7 block_sale — At H, seek one firm bid for the entire block and apply the residual rule if the full size cannot sell.
F8 patient_block — At each review, accept the first firm bid that covers the entire block and meets the reserve.
F9 dealer_tranches — Sell stock to dealers in scheduled portions, using each firm quote once.
F10 benchmark_reprice — After the minimum holding interval, match the eligible featured offer within a preset price band.
F11 lowest_competing_ask — At each review, match the lowest eligible competing listing within the preset price band.
F12 markdown — Reduce the asking price on a preset schedule as inventory ages.
F13 carry_clearance — Switch unsold stock to a clearance price when the next carrying charge exceeds the allowance.
F14 fee_date_clearance — Mark down stock before a known surcharge date and charge the fee on units still held when it falls due.
F15 two_channel_fallback — Sell retail first, then offer only the unsold balance to the designated dealer.
F16 reserve_auction — Auction a purchased lot with a reserve and limited relists, crediting proceeds when the winner pays.
F17 feedback_ask — Lower the ask under a fixed rule after a full in-stock review period without an order.
F18 cohort_price_test — Test two prices on comparable stock, then use net receipts per available unit to select the remaining ask.
F19 incoming_offers — Invite offers and take the first eligible one that meets the reserve in effect at that time.
F20 campaign_fixed_fee — Pay a one-time promotion fee to sell inventory at a fixed ask, including the fee when orders are zero.
F21 campaign_daily_spend — Promote fixed-price inventory under a daily spend cap and charge actual advertising costs to the lot.
F22 sales_labor — Allocate paid prospecting time to fixed-price inventory and count the resulting paid orders.
F23 price_and_spend — Change both the asking price and advertising budget under a preset rule after a period with no fills.
F24 catalog_identification — Identify a purchased item's exact catalog variant and list it under that identity.
F25 break_lot — Buy one indivisible lot, sell its components separately, and attribute their proceeds and costs to the lot.
F26 repack — Split a purchased case into new saleable packs and charge packaging, waste and leftovers to the case.
F27 assemble_kit — Buy compatible components, assemble a kit and sell it, accounting for unused components.
F28 seasonal_service_kit — Repair and test parts, assemble and move the kit, then sell it within a defined seasonal window.
F29 third_party_grade — Pay an independent grader and sell the unit according to its returned grade, including failed grading costs.
F30 test_and_classify — Test an item and offer it according to measured performance, with an as-is outcome for failures.
F31 repair_yield — Repair and test damaged units, sell the working ones, and account for failed repairs and salvage.
F32 physical_transfer — Transport stock from its origin and offer it after arrival, valuing leftovers at their actual location.
F33 venue_transfer — Move an item to a different selling venue and relist it after the transfer delay.
F34 cure_and_assign — Buy a whole claim with a documentation defect, attempt to fix it, then offer the claim for transfer.
F35 postponed_customization — Buy interchangeable blanks and finish each one after receiving customer specifications.
F36 blend_to_spec — Blend inputs to a target specification, test the batch, and sell the accepted or downgraded output.
F37 capacity_subdivision — Reserve a block of capacity and sell measured portions during its term, accounting for unused capacity.
F38 rent_then_dispose — Collect rent on an acquired asset during its term, then sell or otherwise dispose of that same asset.
F39 assign_reservation — Buy a transferable reservation and assign it before expiry or collect an eligible cancellation refund.
F40 collect_then_assign — Collect on a purchased claim, then transfer only the unpaid remainder at H.
F41 scoped_licensing — Acquire rights and grant sublicenses within their scope, term and exclusivity limits.
F42 versioned_access — Acquire source rights, produce access tiers, and attribute subscriptions, upgrades and refunds to the release.
F43 immediate_spot_match — Buy a unit and immediately submit it to an independent live bid, unwinding any unmatched quantity.
F44 overlapping_quotes — Secure firm buy and sell quotes valid for the same size at the same time, then execute the buy first.
F45 order_match — Commit to a purchase before accepting a linked customer order within their shared validity window.
F46 standing_buyback — Buy a qualifying unit and present it immediately under a buyer's standing repurchase terms.
F47 depth_sweep — Buy across available ask levels and sell across available bid levels, accounting for the actual size filled.
F48 issuer_redemption — Buy an eligible unit and present it to the issuer for a cash payout.
F49 set_redemption — Buy complementary units and redeem complete sets with the issuer, accounting for leftover pieces.
F50 break_lot_match — Buy a lot, split it and submit the components to matched buyers before their quotes expire.
F51 build_and_match — Buy the inputs and assemble the deliverable in time to meet an existing buyer's terms.
F52 slot_match — Reserve an upstream time slot and offer that same interval to a matched buyer before either quote expires.
F53 concentrated_inventory — Hold a large share of a thin supply pool until a sale window, including carrying costs and unsold stock.
F54 delivery_window — Hold goods of the required grade and sell during the window when buyers need them to meet obligations.

## Policy families (F) · long.attempt

F55 supplier_rfq_revision — Pay the search cost, allow a scheduled quote revision, and take the lowest compliant supplier quote under the cap.
F56 funded_limit — Set aside cash for a limit buy order, release unused funds at expiry, and resell actual fills.
F57 funded_negotiation — Reserve the purchase budget upfront, accept a qualifying counteroffer, and release unused funds.
F58 unfunded_limit — Pay the submission cost upfront, pay for units only when the limit order fills, and resell them.
F59 unfunded_ascending_bid — In an ascending auction, incur pursuit cost at entry and pay the purchase price only on a winning bid.
F60 unfunded_descending_bid — In a descending auction, incur pursuit cost and buy when the falling ask meets the threshold while stock lasts.
F61 unfunded_negotiation — Incur pursuit cost, then pay for and resell the units only if an eligible counteroffer meets the cap.
F62 funded_ascending_bid — Reserve the budget before an ascending auction, pay the winning price on award, and release unused cash.
F63 funded_descending_bid — Reserve the budget before a descending auction, buy at a qualifying falling price, and release unused cash.
F64 exercise_then_sell — Pay a nonrefundable premium for a right, pay the strike only if exercised, and sell the resulting unit.
F65 paid_referral — Buy a placement and earn a sponsor fee for accepted conversions attributed within the agreed window.
F66 sponsored_delivery — Fund audience access or delivery and earn the sponsor fee on verified delivery, with credits for shortfalls.
F67 pickup_and_salvage — Fund a pickup job, collect the service fee and resell usable recovered material from the same job.
F68 case_recovery — Fund a case and earn a contractual share of accepted recoveries while bearing the cost of unsuccessful cases.
F69 pilot_phase — Fund a pilot deliverable and collect its fee on acceptance, treating any follow-on project separately.
F70 integration_job — Fund the work to deliver a specified interface or data schema and collect the fee on acceptance.
F71 monitoring_term — Fund a defined monitoring period, report qualifying changes, and settle the period's fee and credits.
F72 submit_tender — Pay to prepare a bid, procure and perform only on award, and bear the bid cost even if rejected.
F73 bilateral_netting — Match two parties' reciprocal obligations and earn a fee when settlement completes.
F74 multilateral_cycle — Arrange a cycle of obligations among several consenting parties and earn the fee on completed settlement.

## Policy families (F) · long.account

F75 two_sided_quotes — Fund one balance to quote bids and asks within an inventory cap, then close orders and value the balance once.
F76 sell_rebuy_exit — Buy, sell, potentially repurchase on the same market, and settle all cash and holdings as one position.
F77 conversion_cycle — Fund a sequence of conversions that redeems back into the base currency, accounting for fees and residual balances.
F78 two_phase_recoupment — Fund an initial loss-making sales phase and a later ordinary-price phase, measuring the combined result.

## Policy families (F) · short.cover

F79 timed_cover — Borrow and sell units first, then buy equivalent units at H and return them to the lender.
F80 prepaid_procurement — Collect payment for a specified deliverable, then source and deliver it or refund the shortfall.
F81 inventory_replacement — Sell inventory already on hand, then replenish equivalent units from another venue and rebalance locations.
F82 target_cover — Sell borrowed units, place a lower buy limit to cover them, and buy in the remainder under the horizon rule.
F83 limit_then_backup — Accept prepayment, try a limit purchase until the entry deadline, then use the designated backup source.
F84 protected_cover — After selling borrowed units, cover on either a favorable price target or an adverse price trigger.
F85 staged_cover — Repurchase borrowed units in scheduled fractions, then cover or settle any outstanding obligation.
F86 accept_prepaid_tender — Start from an awarded, prepaid tender and procure the promised delivery under its deadline and refund terms.
F87 backorder — Accept a disclosed prepaid backorder and allocate arriving stock in commitment order.
F88 delivered_supply — Collect the delivered price first, then buy the goods and arrange freight to the customer's destination.
F89 auction_cover — Collect customer proceeds first, bid for supply under a ceiling, and use the agreed backup for missing units.
F90 substitutable_delivery — Presell a specification and fulfill it with eligible substitutes in the contract's stated order of preference.
F91 build_to_order — Collect payment first, then source the components, assemble the product and deliver it.
F92 breakbulk_delivery — Presell packs, buy their parent lot, and split and repack it to fulfill the orders.
F93 cured_claim_delivery — Presell a documentation-qualified claim, then source a whole claim, cure its defect and deliver it on acceptance.
F94 pooled_minimum_order — Pool prepaid orders and buy from the supplier only when the combined quantity meets its minimum.
F95 capacity_delivery — Collect payment for service hours before buying matching capacity for the promised interval.
F96 pooled_capacity — Presell a capacity block and combine compatible supplier slots to deliver it, including switching costs.
F97 outsourced_service — Collect a fixed job fee first, then hire a qualified subcontractor and account for rework and customer credits.
F98 freight_capacity — Accept payment for a shipment before securing a carrier for its route and delivery terms.
F99 consolidated_route — Presell a group of compatible stops and procure one feasible route to serve them.
F100 metered_standby — Collect a standby fee and serve actual calls from a supplier that bills a base charge plus metered use.
F101 metered_allowance — Presell a usage allowance and settle the supplier's base charge, actual usage, overages and credits.
F102 insured_standby — Collect a standby fee and buy cover for the whole promised period, including periods with no calls.
F103 insured_replacement — Sell a replacement promise and buy matching coverage, retaining the cost of exclusions and customer credits.
F104 insured_allowance — Sell a prepaid usage allowance and cover the whole block upstream, settling exclusions and overages.
F105 insured_return — Sell a return right and obtain matching buyback cover, accounting for exercised rights and uncovered returns.

## Economic leg sequences

acquire_exit — Buy an asset or right first, then sell, assign, collect or dispose of it under the exit rule.
acquire_use_dispose — Acquire an asset, earn operating receipts while holding it, then dispose of the asset or remaining right.
reserve_earn_expire — Secure dated capacity or rights, earn during the term, then settle or expire what remains.
fund_bid_exit — Commit pursuit cost or a bid budget, acquire only on a fill or award, then resell the acquired units.
buy_right_exercise_exit — Pay the premium, pay the strike on exercise, then sell the resulting exposure.
fund_attempt_collect — Commit effort or placement cost first and collect external receipts if the agreed result qualifies.
fund_trade_close — Fund a reusable position, trade within it, then settle the balance once at closeout.
buy_sell_rebuy_sell — Buy, make an intermediate sale, repurchase if the rule allows, then sell or settle the remaining position.
sell_cover — Sell or collect binding proceeds first, then source replacement goods or perform the obligation.
buy_match_unwind — Buy or reserve first, seek an immediate matched exit, then close any unmatched exposure.
acquire_redeem — Buy eligible inputs and tender them for redemption, settling any rejected or incomplete quantity.

## Cash return rules

unit_receipts — Attribute proceeds to individual sold units and deduct opening and accrued costs.
parent_receipts — Attribute child sales, fees or installments once to the original lot, asset, job or period.
rents_and_disposal — Credit earned rentals and final disposal proceeds or residual value to the same acquired asset.
refund_and_resale — Reconcile returned bid funds and resale proceeds against the initial debit, treating unused funds as returned capital.
award_and_resale — Count pursuit costs on every attempt, purchase costs on awards and resale receipts on acquired units.
exercise_and_resale — Deduct premiums on all rights and strikes on exercised units, then credit resale of the acquired exposure.
contingent_receipts — Credit fees on qualifying accepted outcomes and include the costs of unsuccessful attempts.
closing_balance — Settle one funded block using final cash, residual holdings, external contributions, withdrawals and outside costs once.
prepaid_cover — Credit upfront proceeds and deduct actual replacement or fulfillment costs, fees, refunds and failure remedies.
issuer_cash — Credit issuer payments on accepted units or sets and the applicable fallback proceeds on the remainder.

## Closing rules

at_h — Hold the exposure to H, then execute the specified terminal sale, cover or valuation.
through_h — Operate or sell throughout the period and settle the remaining exposure at H.
trigger_or_h — Exit when the predefined trigger fires, or apply the fallback at H if it never fires.
event_window — Act only during the declared calendar window and apply the stated delay or cancellation treatment.
tranches — Sell or cover predefined fractions at scheduled times and close any remaining exposure at H.
two_stage — Move from a specified first phase to a second phase at the stated handoff, then settle the result.
auction_deadline — Follow the auction and payment cutoffs, including the policy for a failed award or relist.
entry_expiry — End the opportunity to enter or exercise at its deadline, then settle any exposure already opened by H.
expiry — End the right or capacity slot at its contractual deadline and apply any residual or refund terms.
contract_deadline — Complete delivery, payment, refund or other remedy by the contractual cutoff and settlement window.
immediate — Submit the linked trade while the quote or order is valid and close any failed match by H.

## Leg sequence / cash return headings

[acquire_exit / unit_receipts] — Buy first and credit receipts on the individual units sold or otherwise settled.
[acquire_exit / parent_receipts] — Buy first and attribute the resulting sales, fees or collections to the original lot or right.
[reserve_earn_expire / parent_receipts] — Reserve a block of time or rights, earn within its term, and settle the whole block at expiry.
[acquire_use_dispose / rents_and_disposal] — Own an asset, collect rentals, and settle its disposal or residual alongside the rents.
[reserve_earn_expire / unit_receipts] — Acquire a dated entitlement, credit each unit sold or assigned, and settle unused units at expiry.
[buy_match_unwind / unit_receipts] — Buy, seek an immediate matching exit, and account for filled and unmatched units.
[acquire_redeem / issuer_cash] — Buy redeemable inputs and collect cash from the issuer for accepted units or sets.
[buy_match_unwind / parent_receipts] — Buy a lot or group of inputs and attribute matched component sales or assembled sales to the parent.
[fund_bid_exit / award_and_resale] — Pay pursuit costs for each attempt and pay the purchase price only on awards, then resell what was acquired.
[fund_bid_exit / refund_and_resale] — Fund the bid upfront, recover unused funds, and settle resale proceeds on the units acquired.
[buy_right_exercise_exit / exercise_and_resale] — Pay a premium, pay the strike on exercised units, and account for resale of the underlying units.
[fund_attempt_collect / contingent_receipts] — Fund an attempt and credit its fee on acceptance, retaining costs on failed attempts.
[fund_attempt_collect / parent_receipts] — Fund a job and attribute its service fee and recovered-output sales to that same job.
[fund_trade_close / closing_balance] — Fund one reusable account, execute its trades, and measure the final cash and holdings once.
[buy_sell_rebuy_sell / closing_balance] — Track the initial purchase, sale, possible rebuy and final exit in one funded balance.
[sell_cover / prepaid_cover] — Count upfront sale proceeds and deduct replacement, fulfillment, refunds and other cover costs.

## Individual operations

assemble — Combine the required inputs into a defined deliverable basket or kit.
assign — Transfer an eligible contractual right, booking, licence or claim.
attribute — Allocate a qualified conversion, payout, claim or reversal to the initiating position once.
bid — Commit to a conditional price, auction or offer process.
blend — Combine measured inputs to a target output specification and track grade and yield.
borrow — Borrow fungible inventory for a sale with a replacement obligation.
collect — Pursue contractual settlement, chargeable pickup or a collectible payment.
convert — Exchange or transform inputs through the specified commercial conversion route.
cover — Buy equivalent goods, capacity or contractual coverage for an open liability.
cure — Resolve a defined documentation or eligibility deficiency under a bounded work rule.
customize — Delay final finishing or customization until the stated order trigger.
deliver — Fulfill the specified unit or service under its acceptance terms.
dispose — Sell, salvage or dispose of the remaining property under its closing rule.
exercise — Acquire the underlying goods or service when the purchased right's exercise rule fires.
grade — Obtain a grade through the stated assessment or certification process.
hold — Carry the exposure until the designated trigger, selling window or terminal event.
identify — Resolve the catalog identity or specification of the acquired unit.
integrate — Map and deliver the output to an agreed downstream interface or schema.
license — Grant defined usage rights or access and track scope, caps and royalties.
list — Offer acquired stock for sale under the bound retail or dealer rule.
match — Submit a linked transaction with a qualifying independent counterparty in the stated time window.
meter — Measure actual use or throughput during the service interval.
monitor — Observe the specified sources during a fixed term and deliver qualifying changes.
move — Physically transfer goods by the named route, retaining costs, lead times and location.
negotiate — Request or respond to bilateral offers under the fixed acceptance and expiry rule.
outreach — Spend the specified seller time on prospecting or follow-up and charge that effort.
perform — Carry out a defined service or case process whose costs belong to the position.
pool — Combine compatible orders or supply under a declared allocation and release rule.
produce — Create or prepare the specified output under a bound production budget.
promote — Fund a stated sales campaign, placement or other paid distribution effort.
quote — Maintain genuine executable quotes with the funded inventory and cash limits.
reacquire — Purchase again within the same funded position after an intermediate sale.
recover — Sort usable by-products or realizable salvage and account for the remainder.
redeem — Exchange an eligible unit or complete set for the issuer's settlement.
relist — Move the commercial listing to another venue and apply the receiving venue's rules.
rent — Grant temporary use of an owned asset and collect attributable rental receipts.
repack — Change pack size or packaging and retain the parent-to-child unit mapping.
repair — Restore condition within a precommitted parts and labor limit.
replace — Restore the unit sold from existing inventory under a fixed replenishment and transfer rule.
reserve — Secure a slot, future capacity or an entitlement for the specified interval.
route — Allocate a fixed set of service stops, transfers or delivery legs to an executable route.
settle — Resolve a complete clearing cycle, position or contract into its external cash flows and residual.
source — Acquire qualifying inputs to fulfill a declared obligation or recipe.
split — Break one acquired parent lot into separately saleable or deliverable outputs.
substitute — Use only alternatives allowed by the contract's equivalence rule.
test — Measure condition, performance or composition under a fixed test protocol.

## Ordered operation chains

assemble>deliver — Combine inputs into the promised item, then deliver it.
assemble>list — Build the finished kit, then offer it for sale.
assemble>match — Build the deliverable, then submit it against a matched buyer's terms.
assemble>redeem — Complete the required set, then tender it to the issuer.
bid>deliver — Try to obtain supply by bidding, then fulfill the prepaid order under its fallback rule.
bid>list — Bid for supply, then list only units actually acquired.
bid>perform>deliver — Submit a tender, perform the work on award, then deliver the result.
blend>test>list — Blend the inputs, verify the resulting grade, then offer the batch.
borrow>cover — Borrow units for the opening sale, then buy equivalents to discharge the obligation.
collect>assign — Collect on a claim, then transfer the remaining right.
collect>recover>list — Complete the pickup, recover usable material, then list it for resale.
convert>redeem — Execute the conversion, then redeem the output back into the base currency.
cure>assign — Remedy the eligibility or documentation defect, then transfer the right.
customize>list — Finish the unit to the customer's specifications, then offer the finished item.
exercise>list — Exercise the purchased right to acquire the underlying unit, then list it.
grade>list — Obtain the independent grade, then list the item with that grade.
hold>deliver — Keep eligible goods until the specified delivery window, then deliver them.
hold>dispose — Carry the position to its exit point, then sell or otherwise dispose of it.
hold>list — Hold the stock until the release or pricing condition is met, then list it under that rule.
hold>reacquire>dispose — Carry the position through its intermediate sale, repurchase if the rule allows, then close remaining holdings.
identify>list — Resolve the exact catalog identity, then list the item under that identity.
integrate>deliver — Connect the agreed systems or data, then deliver the working integration.
list>hold>dispose — List in the initial phase, retain remaining stock, then dispose of it in the later phase.
match>deliver — Secure the linked buyer or order, then deliver the matched unit.
match>settle — Match reciprocal obligations, then settle the agreed payments and fee.
monitor>deliver — Track qualifying changes, then deliver the contracted report or service.
move>deliver — Transport the goods or load, then hand them over at the destination.
move>list — Transport stock to the target location, then list it there.
negotiate>list — Negotiate quotes or incoming offers and offer the stock under the family's acceptance rule.
outreach>list — Spend sales effort reaching prospects and offer the stock at the stated ask.
perform>collect — Perform the work and collect a fee when the contractual recovery qualifies.
perform>deliver — Carry out the service, then submit the result for delivery or acceptance.
pool>deliver — Combine compatible supplier slots or resources, then deliver the promised block.
pool>route>deliver — Group compatible stops, plan the feasible route, then serve them.
pool>source>deliver — Combine commitments, procure supply when the minimum is met, then fulfill the orders.
produce>license — Produce the access tiers or content, then license the resulting access.
promote>attribute — Fund the placement, then credit verified deliveries or conversions to it.
promote>list — Promote the inventory and offer it under the family's selling-price rule.
rent>dispose — Earn rent on an asset during its term, then dispose of that same asset.
repair>test>assemble>move>list — Repair and test parts, assemble the kit, transport it and offer it in its selling window.
repair>test>list — Repair the input, test the outcome and offer the qualifying unit for sale.
reserve>cover — Reserve the promised capacity and secure upstream cover for the obligation.
reserve>deliver — Reserve or allocate incoming supply, then deliver it against the backorder.
reserve>match — Reserve an interval of capacity, then match it to a buyer for that interval.
reserve>meter — Secure a capacity block and measure the portion customers actually use.
reserve>meter>deliver — Secure capacity, meter usage and fulfill the prepaid service.
route>match>settle — Arrange a cycle of obligations, confirm the matches and settle the completed cycle.
source>deliver — Procure the specified input or service and deliver it to the customer.
source>move>deliver — Buy at origin, arrange transport and deliver at the promised destination.
split>list — Break the parent lot into saleable components, then list them individually.
split>match — Break the parent lot into parts, then submit them to matched buyers.
split>repack>deliver — Break down the bulk lot, make the promised packs and deliver them.
split>repack>list — Break down the case, form new packs and list them for sale.
substitute>deliver — Choose an equivalent permitted by the contract, then deliver it.
test>list — Test the item and offer it for sale under the resulting condition or performance class.

## Numeric deployment parameters

q — Positive number of opening units committed, measured in the unit defined for the chosen base.
quantity_increment — Smallest positive change in q allowed by the venue or contract.
H_days — Nonnegative number of calendar days from the opening commitment to final closeout.
accepted_unit_fee — Currency earned for each billing unit the payer verifies and accepts.
activation_fee — Fixed charge to start a promotion, incurred even if it generates no sales.
allowance — Amount of usage or service included in the prepaid contract.
asking_price — Posted selling price per quoted item, lot or other stated unit.
attribution_days — Number of days in which a result can be credited to the original placement.
auction_days — Duration of an auction listing in calendar days.
base_charge — Fixed supplier charge for a service period, including periods of zero usage.
bid_ceiling — Highest purchase bid allowed per quoted unit or lot.
borrow_fee — Amount charged for borrowing the units sold before replacement.
campaign_days — Number of calendar days the promotion runs.
carry_allowance — Maximum carrying charge tolerated before switching stock to clearance.
coverage_limit — Maximum contractual exposure the purchased cover will absorb, in the contract's units.
cure_budget — Maximum amount allocated to correcting a claim's documentation or eligibility defect.
daily_budget — Maximum advertising spend per day.
delivery_days — Number of calendar days allowed to deliver the promised goods or service.
effort_hours — Hours of sales labor allocated per unit or operating period.
entry_deadline_days — Number of days after opening by which conditional entry must occur, from zero through H_days.
expiry_days — Number of days from opening until the right or entitlement expires.
fee_fraction — Share of the agreed recovery or other fee base paid to the operator, written as a decimal.
freight_cost — Transportation charge attributable to the lot, shipment or other stated unit.
funded_capital — Amount of money committed to a separately tracked trading balance.
grading_fee — Charge for an independent grading submission.
hourly_rate — Labor cost per hour of allocated effort.
input_count — Integer count of input items required for one parent lot, batch, basket or finished deliverable.
inventory_cap — Maximum inventory the funded position may hold, in the stated units.
lead_days — Number of days before a known event or surcharge when the policy must act.
limit_price — Highest price per quoted unit permitted for a limit purchase or buyback.
markdown_fraction — Decimal share of the stated reference price deducted at a markdown.
meter_rate — Amount charged per measured unit of usage, such as a service-hour.
min_block_qty — Smallest block an order, pooled purchase or full-block sale can accept.
min_hold_days — Minimum number of days the current ask must stay in force before the next repricing.
pack_count — Integer count of primary units in one finished pack.
penalty — Amount owed under the contract if a specified shortfall or failure occurs.
phase_days — Duration of the initial phase before switching to the next pricing or operating rule.
placement_cost — Price paid for the advertising or audience placement, regardless of payout.
premium — Upfront price of an exercise right or the cost of obtaining contractual cover.
price_cap — Highest quoted price the family's acceptance or repricing rule permits.
price_floor — Lowest asking price the family's repricing rule permits.
pursuit_cost — Cost of preparing or pursuing an attempt, including attempts that earn nothing.
quote_offset — Absolute price distance per unit between a posted quote and its chosen benchmark.
quote_ttl_seconds — Number of seconds an executable quote stays valid.
recovery_cost — Amount spent to extract, sort or process recoverable material from a job.
redemption_rate — Cash the issuer pays per accepted redeemable unit or complete set.
relist_count — Maximum number of additional auction listings after the initial listing, as a whole number.
rental_rate — Rental charge per stated unit of use or time.
repair_budget — Maximum amount allocated to parts and labor for a repair.
reserve_price — Minimum acceptable sale price per quoted unit or lot under the policy.
review_days — Number of calendar days between policy reviews, quote checks or price updates.
royalty_rate — Decimal share of the agreed revenue or other royalty base paid for licensed use.
service_fee — Amount the customer owes for the specified service or accepted deliverable.
slot_hours — Number of hours in one reserved or deliverable capacity block.
stop_fraction — Decimal adverse price move that triggers an exit or cover, measured from the policy's stated reference.
strike_price — Price paid per underlying unit when an exercise right is used.
switching_cost — Incremental cost of moving a commitment between qualifying providers or capacity slots.
target_fraction — Decimal favorable price move from the entry reference that triggers the target sale or buyback.
test_cost — Cost of testing a unit or batch under the specified protocol.
test_days — Number of calendar days over which a price or cohort test runs.
tier_rate — Charge per billing unit for a specified access or service tier.
tranche_fraction — Decimal share of the stated position allocated to one scheduled sale or cover tranche.
tranche_interval_days — Number of calendar days between successive scheduled tranches.
transfer_days — Time in calendar days to transfer an item between venues or complete the specified replenishment transfer.
transit_days — Number of calendar days goods spend physically moving from origin to destination.
unit_work_cost — Cost to perform the specified finishing or customization work on one unit.
window_end_days — Number of days after opening when the eligible sale or first-channel window ends.
window_start_days — Number of days after opening when a release or eligible sale window begins.

## Deployment observation · lot_size

lot_size — Number of primary items in one opening lot, or a measured amount when the exposure is divisible.
single — One primary item, job, right or deliverable per quoted lot.
small — Two to five primary items per quoted lot.
dozen_ish — Six to 24 primary items per quoted lot.
large — At least 25 primary items per quoted lot.
divisible_amount — A measured amount of money, time, mass or other exposure with a specified minimum and increment.

## Deployment observation · divisibility

divisibility — The increments in which an opening commitment may be taken.
whole_unit — The item or service can be ordered only in whole units.
whole_lot — The complete quoted lot must be accepted together, even if its contents can later be split.
fractional — A physical or service quantity can be taken in genuine fractional increments.
currency_step — Capital can be committed in permitted monetary increments.

## Deployment observation · sell_liquidity

sell_liquidity — How much demand can absorb the position at the stated price tolerance within the sale window.
scarce — Eligible demand is often absent or smaller than the minimum saleable lot.
limited — Some stock can sell, but more quantity may require a longer wait or a lower price.
unlimited — Demand can absorb the largest proposed q within the stated time and price limits.
unknown — Available evidence does not establish how much can sell on those terms.

## Deployment observation · order_book

order_book — How strongly fill quantity or price depends on market depth and queue position at the chosen size.
tight — Depth, queue position or timing materially affects the price or quantity filled.
relaxed — A representative executable quote is adequate for the specified size and price tolerance.
irrelevant — The sale or settlement uses an off-book process such as an auction, tariff or bilateral contract.
unknown — Sensitivity to depth or queue position has not been established.

## Deployment observation · market_liquidity

market_liquidity — How regularly transactions can execute across the market at the reference size and horizon.
liquid — Executable trades normally occur at the relevant size during the operating window.
illiquid — Transactions or matching opportunities are infrequent in the relevant market and window.
intermittent — Trading opportunities arrive in bursts or at discrete auctions, events or releases.
contract_only — The parties primarily settle by contract, with no meaningful secondary-market turnover measure.
unknown — Available evidence does not establish how regularly this market trades.

## Deployment observation · market_impact

market_impact — Magnitude of the expected change in available depth, prices or fills at the chosen position size.
no_impact — The position is small enough that the policy assumes negligible market response.
some_response — Trading or changing market conditions may alter available depth, quotes or willingness to transact.
high_response — A market response can materially change the price or execution of a later leg.
unknown — Available evidence does not establish the size of the expected response.

## Deployment observation · impact_pattern

impact_pattern — The observed or hypothesized mechanism by which supply, prices, quotes or demand change.
none — The policy assumes ordinary price taking without an additional response mechanism.
depth_use — A trade consumes orders at available prices and can leave less executable quantity for later trades.
competitive_repricing — Competing sellers change prices, affecting visibility, order share or subsequent quotes.
external_supply_change — An outside event, such as product discontinuation, changes the supply available to trade.
supply_corner — Concentrated holdings restrict how much supply remains available to other buyers.
exclusionary_pricing — Loss-making prices can weaken rivals, with later recovery of the initial losses uncertain.
reference_depression — A sale pushes down the reference price before a possible repurchase.
wash_volume — Turnover between related accounts creates apparent trading activity without equivalent independent demand.
shill_bidding — Bidding by an interested party inflates apparent independent willingness to pay.
phantom_depth — Displayed orders disappear or cannot be filled in the quantities the book appeared to offer.
bid_suppression — Coordinated bidding or abstention reduces auction competition and can change the award price.
false_scarcity — Claims of limited stock or urgency misrepresent the supply actually available.
delivery_squeeze — A delivery deadline concentrates demand for a narrow set of eligible goods.

## Deployment observation · impact_actor

impact_actor — The party or event responsible for the observed or hypothesized market response.
none — The scenario identifies no material initiator of a market response.
operator — The operator's own trade, holdings or price change initiates the response.
other_participants — Independent market participants initiate the response.
related_parties — Interested or commonly controlled parties initiate the activity affecting the market evidence.
external_event — An event outside the participants' transactions initiates the change.
unknown — Available evidence does not identify who or what initiated the response.

## Route identity and shortname

F.B.S — The literal family ID, buy arrangement ID and sell arrangement ID joined by periods, in that order.
instrument_shortname — The explorer's compact, deterministic name for a valid F–B–S combination.
family-buyrole-sellrole-n — The shortname layout, with four parts separated by hyphens.
family — The literal policy family ID used as the first part of the shortname.
buyrole — The buy arrangement's role, shortened where an alias is defined.
sellrole — The sell arrangement's role, shortened where an alias is defined.
n — The route's numeric suffix, calculated as (F index × 28 + B index) × 41 + S index and written in lowercase base 36.
base 36 — A compact number system using digits 0–9 followed by letters a–z for values 10–35.
retail — Shortname alias for retail_marketplace.
auction — Shortname alias for auction_market.
spot — Shortname alias for market_spot.
provider — Shortname alias for service_provider.

## Exit policy (catalogue 2.1)

F106 configured_exit — Configured exit. Acquire the unit by an ordinary purchase and sell it under the attached exit policy: its reference, update and execution decide the asks and the fills, and its final sale and residual close what remains at H. One acquisition and one configured sale. The exit policy is part of the instrument: the same route under two policies produces different sales and different training labels.
S41 market_spot-limit_order-different_from_buy — Rest a native sell limit order on a spot market outside the buying venue set. It fills only at or above the limit; track the queue and partial fills, and reconcile a cancellation with late fills. Use one designated selling venue or direct buyer channel outside the buying venue set.
S42 market_spot-book_sweep-same_as_buy — Sell into independent, executable spot bids. Use the size-weighted price at the successive executable bid levels reached by q. Use the same named market for purchase and sale. This includes successive sales and purchases in a single market.
S43 retail_marketplace-formula-same_as_buy — Offer units to end buyers through the named retail marketplace. The ask follows a fixed rule using eligible reference prices, grade or another stated variable. Use the same named market for purchase and sale. This includes successive sales and purchases in a single market.
S44 retail_marketplace-price_discovery-same_as_buy — Offer units to end buyers through the named retail marketplace. The operator tests or revises asks against offers or order flow under the fixed feedback rule. Use the same named market for purchase and sale. This includes successive sales and purchases in a single market.
execute_sale — Sell under the attached exit policy: reference, update and execution.
exit_policy_h — The exit policy decides the sales until H; its final sale and residual close what remains at H.
exit_policy — The exit policy: how the instrument's sale is priced and executed — a profile with its reference (which observations establish a price), update (when the ask changes or a quote is reassessed) and execution (when orders are submitted or accepted and what size can fill), and the settings those choices make active. Part of the instrument; its revision is stored with every decision.
buy_box — Buy Box (exit profile): A marketplace with a featured offer: the price follows a reference competitor; briefly jump under the rival, then restore slightly above it; without a rival, reduce toward liquidation on pace to H.
dealer — Dealer / market maker (exit profile): Only the dealer trades: sell at the reserve trigger, follow a ladder of tiers from the top, and liquidate what is left by H.
comparables — Free market (comparables) (exit profile): Price from similar completed sales, then mark down on pace until sold through, aware of P34's predicted profit.
deep_book — Deep order book (exit profile): Close the whole position at the spot bids, or by a resting limit.
shallow_book — Shallow order book (exit profile): Sell as fresh bids arrive, in tranches, or by a resting limit, closing out by H.
featured_offer — Featured offer (Buy Box) (exit reference): The eligible rival's featured offer, the operator excluded; without one, the previous valid market price within its age bound.
dealer_tiers — Dealer tiers (exit reference): A dealer's firm executable bids, by tier or as whole-block quotes.
comparable_sales — Comparable sales (exit reference): Completed sales of matching items within the lookback, reduced by the estimator.
executable_depth — Executable depth (exit reference): The bids accessible in the book now, level by level.
pulse_and_pace — Pulse and pace (exit update): Undercut the rival briefly each cycle, restore above it, and cut further when sales fall behind the target curve.
match_reference — Match the reference (exit update): Re-read the reference at each review and post the ask its rule gives.
pace_markdown — Pace markdown (exit update): Hold while sales are on the target curve; cut by the deficit and its increase when behind (PID-like).
fixed_ask — Fixed opening ask (exit update): Post the opening ask (e.g. computed from comparables at entry) and keep it.
zero_order_markdown — Zero-order markdown (exit update): Cut by a fixed step at each review without an order.
take_quote — Take the quote (exit update): Reassess the executable quote at each decision; no ask is posted.
customer_orders — Customer orders (exit execution): End buyers fill the posted ask; units leave as orders arrive.
reserve_trigger — Reserve trigger (exit execution): Accept a firm bid at or above the reserve as soon as one exists.
at_horizon — At H (exit execution): Sell what the book or the dealer takes at H.
on_arrival — On arrival (exit execution): Sell into each fresh eligible bid as it arrives, net of what was consumed before.
immediate — Immediately (exit execution): Sell across the accessible depth now.
rest_limit — Resting limit (exit execution): Rest a native sell limit; track the queue and partial fills.
scheduled — Scheduled tranches (exit execution): Offer a share of the position at fixed intervals.
policy_revision — Policy revision (exit policy setting, text): Your revision label for this policy (e.g. comps/1). Raise it whenever the sell rule, the estimator or a pricing input changes: it is stored with every scored deal and every price decision, so a replay knows which rule priced it.
source — Reference source (exit policy setting, text): Which observations establish the reference price (the feed, archive or venue page) and their as-of rule, e.g. "USD resale archive, completed_at < review_at".
max_age_min — Maximum reference age (minutes) (exit policy setting, number): The oldest reference observation a decision may use. An older one counts as missing. At least 0.
missing_reference — When the reference is missing (exit policy setting, enum): What a decision does without a fresh reference: wait (no change), use the previous valid price, or read a fallback source. Values: wait, previous_valid, fallback_source.
fallback_source — Fallback source (exit policy setting, text): Where the previous valid price or the fallback reference comes from, and its own age bound. Active when missing_reference is previous_valid, fallback_source.
matching — Matching rule (exit policy setting, text): Which completed sales count as comparable: the attributes that must match (catalogue id, condition, currency…) and what is excluded (bundles, refunds…). Active when reference is comparable_sales.
lookback_days — Lookback (days) (exit policy setting, number): How far back completed sales are eligible, as of each review. At least 1e-06. Active when reference is comparable_sales.
min_comps — Minimum comparables (exit policy setting, integer): The fewest matched sales an estimate needs; with fewer the reference counts as missing. At least 1. Active when reference is comparable_sales.
estimator — Estimator (exit policy setting, enum): How the matched prices become one reference: the median, a weighted median (bind the weights in the matching rule) or a quantile. Values: median, weighted_median, quantile. Active when reference is comparable_sales.
quantile_pct — Quantile (%) (exit policy setting, number): The quantile of the matched prices, in percent (50 = the median). At least 0. At most 100. Active when reference is comparable_sales and estimator is quantile.
review_min — Review interval (minutes) (exit policy setting, number): How often the operator re-reads the reference and may change the ask. At least 1e-06. Active when update is pulse_and_pace, match_reference, pace_markdown, zero_order_markdown.
floor — Floor price (exit policy setting, number, optional): The lowest ask any update may post (optional). Leave it empty for none. At least 0. Active when execution is customer_orders.
cap — Cap price (exit policy setting, number, optional): The highest ask any update may post (optional; at least the floor). At least 0. Active when execution is customer_orders.
pulse_below_pct — Undercut (%) (exit policy setting, number): At each pulse start the ask is the eligible rival's price less this percent. At least 1e-06. At most 100. Active when update is pulse_and_pace.
restore_above_pct — Restore above (%) (exit policy setting, number): At each pulse end the ask is restored to the rival's price plus this percent. At least 1e-06. Active when update is pulse_and_pace.
pulse_minutes — Time under (minutes) (exit policy setting, number): How long each undercut lasts. It must be shorter than the cycle. At least 1e-06. Active when update is pulse_and_pace.
cycle_minutes — Cycle (minutes) (exit policy setting, number): Time from one pulse start to the next. At least 1e-06. Active when update is pulse_and_pace.
previous_price — Previous market price (exit policy setting, text): Which price stands in when no eligible rival is present (the previous valid market price and its age bound). Active when update is pulse_and_pace.
pace_curve — Sell-through curve (exit policy setting, enum): The cumulative sales target over time: linear from opening to H, or a custom curve (seasonality, a delayed listing). Values: linear, custom. Active when update is pulse_and_pace, pace_markdown.
curve_definition — Custom curve (exit policy setting, text): The cumulative target C(t) as a share of the opening quantity at each point in time. Active when pace_curve is custom.
pace_gain — Pace gain (exit policy setting, number): Percent cut per unit of sales deficit e = max(0, (C(t) - sold) / q0). At least 1e-06. Active when update is pulse_and_pace, pace_markdown.
acceleration — Acceleration (exit policy setting, number): Extra percent cut per unit of the deficit's increase since the previous review. At least 1e-06. Active when update is pulse_and_pace, pace_markdown.
max_step_pct — Maximum step (%) (exit policy setting, number): The largest cut of one review, in percent. At least 1e-06. At most 100. Active when update is pulse_and_pace, pace_markdown.
zero_cut_pct — Cut without orders (%) (exit policy setting, number): The cut applied at a review when no order arrived since the previous one. At least 1e-06. At most 100. Active when update is zero_order_markdown.
dealer_terms — Dealer terms (exit policy setting, text): The dealer, its quote identity and expiry rules, and how a firm bid is requested or accepted. Active when profile is dealer.
tier_basis — Tier basis (exit policy setting, enum): Marginal tiers fill in order (2 at 100 then 3 at 95); whole-block quotes are alternatives and one is chosen. Values: marginal, whole_block. Active when profile is dealer.
reserve — Reserve (exit policy setting, number): The local trigger: a firm executable bid at or above this net price is accepted. At least 0. Active when execution is reserve_trigger.
depth_terms — Depth terms (exit policy setting, text): Which levels of the book are eligible, the price tolerance, and how fills are booked. Active when profile is deep_book, shallow_book.
fresh_capacity — Fresh capacity (exit policy setting, text): How a newly arrived bid is told from one already consumed: quote identity, version, and the consumption subtracted. Active when execution is on_arrival.
limit — Limit price (exit policy setting, number): The resting sell limit. At least 1e-06. Active when execution is rest_limit.
limit_terms — Limit terms (exit policy setting, text): The order type the venue supports, queue handling, cancellation and partial fills. Active when execution is rest_limit.
tranche_pct — Tranche (%) (exit policy setting, number): The share of the position offered at each scheduled tranche. At least 1e-06. At most 100. Active when execution is scheduled.
tranche_min — Tranche interval (minutes) (exit policy setting, number): Time between tranches. At least 1e-06. Active when execution is scheduled.
forecast — Forecast feedback (exit policy setting, enum): review = compare P34's opening profit with the projected net profit at each review and choose hold or the allowed cut by expected value; off = no feedback. Values: off, review. Active when update is pace_markdown, pulse_and_pace.
forecast_gap_amount — Forecast gap (exit policy setting, number): When P34's opening profit exceeds the projection by more than this amount, hold and cut are compared by expected net result (a tie holds). At least 0. Active when forecast is review.
demand_model — Demand model (exit policy setting, text): How the probability of an order at a given ask and days remaining is estimated (from matched exposures and completed sales). Active when forecast is review.
terminal — Final sale at H (exit policy setting, enum): What closes the remaining stock at H: take what is available, a clearance sale, or nothing (the residual rule only). Values: take_available, clearance, residual_only.
terminal_terms — Final sale terms (exit policy setting, text): The terms of the final sale (e.g. "Day 30 from receipt, cancel listings and take fresh dealer bids net of fees").
residual — Residual (exit policy setting, enum): What happens to the units still unsold after the final sale: written off, or a supported net salvage per unit. Values: write_off, net_salvage.
salvage — Salvage per unit (exit policy setting, number): The supported net salvage value per remaining unit. Active when residual is net_salvage.
