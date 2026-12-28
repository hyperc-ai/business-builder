# P34 instrument grammar

From the market brief, choose one policy family F, one buy arrangement B and one sell arrangement S. Return the shortname and one paragraph in execution order. Name the unit, opening commitment, operations, payer, exit, deadline, costs and residual on failure. Leave unsupported amounts unbound.

## Allowed combinations

Read each arrangement ID as `role-price-scope` plus any suffix. On each side, a family filter matches a role, price or arrangement index. `+` means AND, `/` means OR. O = ordinary buys (all B except 16–19). U = unit sales (all S except 21–24, 28, 32–34, 36–37). Apply both side filters and the venue rules below.

- Selling on `one_of_buy_venues` requires buy scope `multiple`. Selling on `same_as_buy` excludes buy scope `internal`.
- Families `venue_transfer` and `inventory_replacement` require `different_from_buy`. Family `sell_rebuy_exit` requires buy scope `one` and sell scope `same_as_buy`.

## B · buy arrangements

```text
0 market_spot-spot-one
1 supplier-posted_fixed-one
2 supplier-posted_fixed-multiple
3 paid_traffic-posted_fixed-one-seller_lead
4 market_spot-posted_fixed-one
5 rights_holder-negotiated-one
6 service_provider-contract_rate-one
7 rights_holder-contract_rate-one
8 dealer-firm_quote-one
9 supplier-firm_quote-one
10 market_spot-book_sweep-one
11 market_spot-spot-multiple
12 dealer-price_discovery-multiple
13 market_spot-limit_order-one
14 direct_seller-negotiated-one
15 auction_market-auction-one
16 rights_holder-by_leg-one
17 paid_traffic-posted_fixed-one-media_placement
18 own_operations-internal_cost-internal
19 market_spot-by_leg-one
20 rights_holder-posted_fixed-one
21 service_provider-contract_rate-multiple
22 service_provider-posted_fixed-one
23 carrier-posted_fixed-one
24 service_provider-metered_tariff-one
25 dealer-posted_fixed-one
26 dealer-negotiated-one
27 direct_seller-posted_fixed-one
```

## S · sell arrangements

```text
0 market_spot-spot-same_as_buy
1 retail_marketplace-posted_fixed-same_as_buy
2 retail_marketplace-posted_fixed-different_from_buy
3 retail_marketplace-posted_fixed-multiple
4 market_spot-limit_order-same_as_buy
5 market_spot-by_leg-same_as_buy
6 market_spot-triggered_spot-same_as_buy
7 dealer-firm_quote-different_from_buy
8 consignment-posted_fixed-different_from_buy
9 retail_marketplace-formula-different_from_buy
10 retail_marketplace-schedule-different_from_buy
11 retail_marketplace-by_leg-different_from_buy
12 retail_then_dealer-by_leg-multiple
13 auction_market-auction-different_from_buy
14 retail_marketplace-price_discovery-different_from_buy
15 retail_marketplace-negotiated-different_from_buy
16 paid_traffic-posted_fixed-different_from_buy
17 direct_buyer-posted_fixed-different_from_buy
18 paid_traffic-price_discovery-different_from_buy
19 direct_buyer-negotiated-different_from_buy
20 direct_buyer-contract_rate-different_from_buy
21 direct_buyer-metered_tariff-different_from_buy
22 rental_channel-by_leg-multiple
23 licensee-contract_rate-different_from_buy
24 subscriber-schedule-different_from_buy
25 market_spot-spot-different_from_buy
26 dealer-contract_rate-different_from_buy
27 market_spot-book_sweep-different_from_buy
28 issuer-redemption_rate-contract_settlement
29 market_spot-spot-multiple
30 market_spot-spot-one_of_buy_venues
31 dealer-firm_quote-same_as_buy
32 sponsor-contingent_fee-contract_settlement
33 service_and_resale-by_leg-multiple
34 direct_buyer-contingent_fee-contract_settlement
35 direct_buyer-contract_rate-contract_settlement
36 subscriber-contract_rate-contract_settlement
37 clearing_client-contingent_fee-contract_settlement
38 dealer-negotiated-different_from_buy
39 direct_buyer-firm_quote-different_from_buy
40 direct_buyer-formula-different_from_buy
```

## F · policy families

Each [leg sequence / cash return] heading binds the rows below it. Each row gives the family index, family ID, buy filter, sell filter, ordered operations, close rule, then any family-specific numeric terms. `>` orders operations. H is the opening-to-close horizon.

### long.asset · buy an asset or right

```text
[acquire_exit / unit_receipts]
0 timed_sale O spot hold at_h
1 fixed_ask_resale O posted_fixed list through_h asking_price
2 profit_target O limit_order hold trigger_or_h target_fraction
3 bracket_sale O market_spot+by_leg hold trigger_or_h target_fraction stop_fraction
4 trailing_exit O triggered_spot hold trigger_or_h stop_fraction
5 calendar_release O posted_fixed hold>list event_window window_start_days window_end_days
6 staged_sale O spot hold tranches tranche_fraction tranche_interval_days
7 block_sale O firm_quote hold at_h min_block_qty
8 patient_block O firm_quote hold trigger_or_h reserve_price review_days — first qualifying full-block bid
9 dealer_tranches O firm_quote hold tranches tranche_fraction tranche_interval_days
10 benchmark_reprice O formula list through_h review_days min_hold_days price_floor price_cap
11 lowest_competing_ask O formula list through_h review_days price_floor price_cap
12 markdown O schedule list through_h review_days markdown_fraction
13 carry_clearance O retail_marketplace+by_leg hold>list two_stage review_days carry_allowance
14 fee_date_clearance O schedule list event_window lead_days markdown_fraction
15 two_channel_fallback O retail_then_dealer list two_stage window_end_days — retail first, dealer fallback
16 reserve_auction O auction list auction_deadline reserve_price auction_days relist_count
17 feedback_ask O price_discovery list through_h review_days markdown_fraction
18 cohort_price_test O price_discovery list through_h test_days
19 incoming_offers O negotiated negotiate>list through_h reserve_price review_days
20 campaign_fixed_fee O paid_traffic+posted_fixed promote>list through_h activation_fee campaign_days asking_price
21 campaign_daily_spend O paid_traffic+posted_fixed promote>list through_h daily_budget campaign_days asking_price
22 sales_labor O posted_fixed outreach>list through_h effort_hours hourly_rate review_days
23 price_and_spend O paid_traffic+price_discovery promote>list through_h review_days daily_budget markdown_fraction
24 catalog_identification O U identify>list through_h
29 third_party_grade O U grade>list through_h grading_fee
30 test_and_classify O U test>list through_h test_cost
31 repair_yield O U repair>test>list through_h repair_budget test_cost
32 physical_transfer O U move>list through_h transit_days freight_cost
33 venue_transfer O U relist through_h transfer_days
34 cure_and_assign O U cure>assign through_h cure_budget
35 postponed_customization O U customize>list through_h unit_work_cost
53 concentrated_inventory O U hold>dispose at_h window_start_days
54 delivery_window O U hold>deliver event_window window_start_days window_end_days
[acquire_exit / parent_receipts]
25 break_lot O U split>list through_h
26 repack O U split>repack>list through_h input_count pack_count
27 assemble_kit O U assemble>list through_h input_count
28 seasonal_service_kit O U repair>test>assemble>move>list event_window window_start_days window_end_days
36 blend_to_spec O U blend>test>list through_h input_count test_cost
40 collect_then_assign O U collect>assign at_h
42 versioned_access O subscriber produce>license expiry tier_rate expiry_days
[reserve_earn_expire / parent_receipts]
37 capacity_subdivision O metered_tariff reserve>meter expiry slot_hours meter_rate
41 scoped_licensing O licensee license expiry royalty_rate expiry_days
[acquire_use_dispose / rents_and_disposal]
38 rent_then_dispose O rental_channel rent>dispose at_h rental_rate
[reserve_earn_expire / unit_receipts]
39 assign_reservation O U assign expiry expiry_days
[buy_match_unwind / unit_receipts]
43 immediate_spot_match spot/posted_fixed/firm_quote spot/firm_quote match immediate quote_ttl_seconds
44 overlapping_quotes firm_quote firm_quote match immediate quote_ttl_seconds
45 order_match O contract_rate/firm_quote match>deliver immediate quote_ttl_seconds
46 standing_buyback O contract_rate match immediate quote_ttl_seconds
47 depth_sweep book_sweep book_sweep match immediate quote_ttl_seconds
52 slot_match O firm_quote/contract_rate reserve>match immediate slot_hours quote_ttl_seconds
[acquire_redeem / issuer_cash]
48 issuer_redemption O issuer redeem immediate redemption_rate
49 set_redemption O issuer assemble>redeem immediate input_count redemption_rate
[buy_match_unwind / parent_receipts]
50 break_lot_match O spot/firm_quote/contract_rate split>match immediate quote_ttl_seconds
51 build_and_match O spot/firm_quote/contract_rate assemble>match immediate input_count quote_ttl_seconds
```

### long.attempt · commit pursuit cost, premium, deposit or work per attempt, including misses

```text
[fund_bid_exit / award_and_resale]
55 supplier_rfq_revision price_discovery U negotiate>list entry_expiry review_days entry_deadline_days price_cap
58 unfunded_limit limit_order U bid>list entry_expiry limit_price entry_deadline_days
59 unfunded_ascending_bid auction U bid>list auction_deadline bid_ceiling entry_deadline_days
60 unfunded_descending_bid auction U bid>list auction_deadline bid_ceiling entry_deadline_days
61 unfunded_negotiation negotiated U negotiate>list entry_expiry price_cap entry_deadline_days
[fund_bid_exit / refund_and_resale]
56 funded_limit limit_order U bid>list entry_expiry limit_price entry_deadline_days
57 funded_negotiation negotiated U negotiate>list entry_expiry price_cap entry_deadline_days
62 funded_ascending_bid auction U bid>list auction_deadline bid_ceiling entry_deadline_days
63 funded_descending_bid auction U bid>list auction_deadline bid_ceiling entry_deadline_days
[buy_right_exercise_exit / exercise_and_resale]
64 exercise_then_sell 16 U exercise>list entry_expiry premium strike_price entry_deadline_days
[fund_attempt_collect / contingent_receipts]
65 paid_referral 17 sponsor promote>attribute contract_deadline placement_cost attribution_days — sponsor pays per accepted conversion
66 sponsored_delivery 17 sponsor promote>attribute contract_deadline placement_cost accepted_unit_fee — sponsor pays per verified delivery
68 case_recovery 18 contingent_fee perform>collect contract_deadline fee_fraction pursuit_cost
69 pilot_phase 18 contract_rate perform>deliver contract_deadline service_fee pursuit_cost — fee on accepted pilot
70 integration_job 18 contract_rate integrate>deliver contract_deadline service_fee pursuit_cost
71 monitoring_term 18 subscriber monitor>deliver contract_deadline service_fee
72 submit_tender 18 contract_rate bid>perform>deliver contract_deadline pursuit_cost service_fee
73 bilateral_netting 18 clearing_client match>settle contract_deadline service_fee pursuit_cost
74 multilateral_cycle 18 clearing_client route>match>settle contract_deadline service_fee pursuit_cost
[fund_attempt_collect / parent_receipts]
67 pickup_and_salvage 18 service_and_resale collect>recover>list through_h service_fee recovery_cost
```

### long.account · fund one reusable balance and settle it once

```text
[fund_trade_close / closing_balance]
75 two_sided_quotes limit_order limit_order quote at_h funded_capital quote_offset inventory_cap review_days
77 conversion_cycle O issuer convert>redeem immediate funded_capital
78 two_phase_recoupment O retail_marketplace+by_leg list>hold>dispose two_stage phase_days funded_capital — fund losses in phase one, reconcile both phases
[buy_sell_rebuy_sell / closing_balance]
76 sell_rebuy_exit O spot hold>reacquire>dispose two_stage funded_capital
```

### short.cover · collect proceeds first, then buy cover or fulfill the promise

```text
[sell_cover / prepaid_cover]
79 timed_cover O U borrow>cover at_h borrow_fee
80 prepaid_procurement O U source>deliver contract_deadline delivery_days penalty
81 inventory_replacement O U replace immediate transfer_days freight_cost
82 target_cover limit_order U borrow>cover trigger_or_h target_fraction entry_deadline_days
83 limit_then_backup limit_order U bid>deliver trigger_or_h limit_price entry_deadline_days delivery_days
84 protected_cover 19 U borrow>cover trigger_or_h target_fraction stop_fraction
85 staged_cover O U borrow>cover tranches tranche_fraction tranche_interval_days
86 accept_prepaid_tender O contract_rate source>deliver contract_deadline delivery_days penalty
87 backorder O U reserve>deliver contract_deadline delivery_days penalty
88 delivered_supply O U source>move>deliver contract_deadline delivery_days freight_cost
89 auction_cover auction U bid>deliver contract_deadline bid_ceiling delivery_days
90 substitutable_delivery O U substitute>deliver contract_deadline delivery_days penalty
91 build_to_order O U assemble>deliver contract_deadline input_count delivery_days
92 breakbulk_delivery O U split>repack>deliver contract_deadline input_count pack_count delivery_days
93 cured_claim_delivery O U cure>assign contract_deadline cure_budget delivery_days
94 pooled_minimum_order O U pool>source>deliver contract_deadline min_block_qty delivery_days
95 capacity_delivery O U source>deliver contract_deadline slot_hours delivery_days
96 pooled_capacity O U pool>deliver contract_deadline slot_hours switching_cost
97 outsourced_service O U perform>deliver contract_deadline service_fee delivery_days
98 freight_capacity O U move>deliver contract_deadline freight_cost delivery_days
99 consolidated_route O U pool>route>deliver contract_deadline delivery_days freight_cost
100 metered_standby metered_tariff contract_rate reserve>meter>deliver contract_deadline base_charge meter_rate — cover actual calls, including idle base cost
101 metered_allowance metered_tariff contract_rate reserve>meter>deliver contract_deadline base_charge meter_rate allowance
102 insured_standby O contract_rate reserve>cover contract_deadline premium coverage_limit — buy whole-term cover, including idle periods
103 insured_replacement O contract_rate cover contract_deadline premium coverage_limit
104 insured_allowance O contract_rate reserve>cover contract_deadline premium allowance coverage_limit
105 insured_return O contract_rate cover contract_deadline premium coverage_limit — cover an exercised return right
```

## Deployment terms

Every family accepts `q` > 0, positive `quantity_increment` and `H_days` ≥ 0. Extra numeric terms above apply only to their family. Use finite numbers and respect contract increments. `input_count`, `pack_count` and `relist_count` are integers. Optional observations take one value per supplied field and leave route eligibility unchanged. Lot bands count contents per opening unit (1, 2–5, 6–24, 25+). Unlimited sell liquidity covers the largest proposed q within the price and time limits. A tight order book means fills depend on depth or queue.

```text
lot_size single small dozen_ish large divisible_amount
divisibility whole_unit whole_lot fractional currency_step
sell_liquidity scarce limited unlimited unknown
order_book tight relaxed irrelevant unknown
market_liquidity liquid illiquid intermittent contract_only unknown
market_impact no_impact some_response high_response unknown
impact_pattern none depth_use competitive_repricing external_supply_change supply_corner exclusionary_pricing reference_depression wash_volume shill_bidding phantom_depth bid_suppression false_scarcity delivery_squeeze
impact_actor none operator other_participants related_parties external_event unknown
```

Route ID = F.B.S using literal IDs. `instrument_shortname` = `family-buyrole-sellrole-n`. Shorten roles retail_marketplace→retail, auction_market→auction, market_spot→spot, service_provider→provider. Write n = (F index × 28 + B index) × 41 + S index in lowercase base 36.
