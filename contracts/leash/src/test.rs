#![cfg(test)]
extern crate std;

use super::*;
use soroban_sdk::testutils::{Address as _, Ledger};
use soroban_sdk::{token::StellarAssetClient, Address, Env, String};

struct Setup<'a> {
    env: Env,
    leash: LeashClient<'a>,
    token: token::Client<'a>,
    owner: Address,
    shop: Address,
}

fn setup<'a>() -> Setup<'a> {
    let env = Env::default();
    env.mock_all_auths();
    env.ledger().set_timestamp(1_000_000);
    let owner = Address::generate(&env);
    let agent = Address::generate(&env);
    let shop = Address::generate(&env);
    let sac = env.register_stellar_asset_contract_v2(owner.clone());
    let token_addr = sac.address();
    StellarAssetClient::new(&env, &token_addr).mint(&owner, &1_000);
    let id = env.register(Leash, ());
    let leash = LeashClient::new(&env, &id);
    leash.init(
        &owner,
        &agent,
        &token_addr,
        &Policy { daily_cap: 100, total_cap: 250, expires_at: 0, paused: false },
    );
    leash.deposit(&owner, &500);
    leash.allow(&shop, &60);
    let token = token::Client::new(&env, &token_addr);
    Setup { env, leash, token, owner, shop }
}

fn memo(env: &Env) -> String {
    String::from_str(env, "test")
}

#[test]
fn approves_within_policy() {
    let s = setup();
    let d = s.leash.pay(&s.shop, &40, &memo(&s.env));
    assert_eq!(d, Decision::Approved(60));
    assert_eq!(s.token.balance(&s.shop), 40);
    let st = s.leash.status();
    assert_eq!(st.spent_today, 40);
    assert_eq!(st.payments, 1);
}

#[test]
fn denies_unknown_merchant_and_moves_nothing() {
    let s = setup();
    let stranger = Address::generate(&s.env);
    let d = s.leash.pay(&stranger, &10, &memo(&s.env));
    assert_eq!(d, Decision::Denied(Reason::MerchantNotAllowed));
    assert_eq!(s.token.balance(&stranger), 0);
    assert_eq!(s.leash.status().denials, 1);
}

#[test]
fn per_payment_daily_and_total_caps() {
    let s = setup();
    assert_eq!(s.leash.pay(&s.shop, &61, &memo(&s.env)), Decision::Denied(Reason::OverPerPaymentCap));
    assert_eq!(s.leash.pay(&s.shop, &60, &memo(&s.env)), Decision::Approved(40));
    assert_eq!(s.leash.pay(&s.shop, &41, &memo(&s.env)), Decision::Denied(Reason::OverDailyCap));
    // next day the daily window resets, but the lifetime cap still applies
    s.env.ledger().set_timestamp(1_000_000 + DAY);
    assert_eq!(s.leash.pay(&s.shop, &60, &memo(&s.env)), Decision::Approved(40));
    assert_eq!(s.leash.pay(&s.shop, &40, &memo(&s.env)), Decision::Approved(0));
    s.env.ledger().set_timestamp(1_000_000 + 2 * DAY);
    // lifetime so far: 160 of 250
    assert_eq!(s.leash.pay(&s.shop, &60, &memo(&s.env)), Decision::Approved(40));
    assert_eq!(s.leash.pay(&s.shop, &40, &memo(&s.env)), Decision::Denied(Reason::OverTotalCap));
    assert_eq!(s.leash.pay(&s.shop, &30, &memo(&s.env)), Decision::Approved(10));
    assert_eq!(s.leash.status().spent_total, 250);
}

#[test]
fn kill_switch_and_expiry() {
    let s = setup();
    s.leash.set_paused(&true);
    assert_eq!(s.leash.pay(&s.shop, &10, &memo(&s.env)), Decision::Denied(Reason::Paused));
    s.leash.set_paused(&false);
    assert_eq!(s.leash.pay(&s.shop, &10, &memo(&s.env)), Decision::Approved(90));
    s.leash.set_limits(&100, &250, &(1_000_000 + 10));
    s.env.ledger().set_timestamp(1_000_000 + 10);
    assert_eq!(s.leash.pay(&s.shop, &10, &memo(&s.env)), Decision::Denied(Reason::Expired));
}

#[test]
fn revoke_and_withdraw() {
    let s = setup();
    s.leash.revoke(&s.shop);
    assert_eq!(s.leash.pay(&s.shop, &10, &memo(&s.env)), Decision::Denied(Reason::MerchantNotAllowed));
    s.leash.withdraw(&s.owner, &500);
    assert_eq!(s.token.balance(&s.owner), 1_000);
}

#[test]
fn insufficient_funds() {
    let s = setup();
    s.leash.withdraw(&s.owner, &480);
    assert_eq!(s.leash.pay(&s.shop, &30, &memo(&s.env)), Decision::Denied(Reason::InsufficientFunds));
}

#[test]
fn rejects_bad_policy_and_double_init() {
    let s = setup();
    assert_eq!(s.leash.try_set_limits(&300, &100, &0), Err(Ok(Error::InvalidPolicy)));
    let t = s.leash.status().token;
    let a = Address::generate(&s.env);
    assert_eq!(
        s.leash.try_init(&s.owner, &a, &t, &Policy { daily_cap: 1, total_cap: 1, expires_at: 0, paused: false }),
        Err(Ok(Error::AlreadyInitialized))
    );
}

#[test]
fn only_agent_can_pay() {
    let env = Env::default();
    env.ledger().set_timestamp(1_000_000);
    let owner = Address::generate(&env);
    let agent = Address::generate(&env);
    let shop = Address::generate(&env);
    let sac = env.register_stellar_asset_contract_v2(owner.clone());
    let id = env.register(Leash, ());
    let leash = LeashClient::new(&env, &id);
    env.mock_all_auths();
    leash.init(&owner, &agent, &sac.address(), &Policy { daily_cap: 100, total_cap: 250, expires_at: 0, paused: false });
    let _ = leash.pay(&shop, &1, &String::from_str(&env, "x"));
    let auths = env.auths();
    assert_eq!(auths.last().unwrap().0, agent);
}
