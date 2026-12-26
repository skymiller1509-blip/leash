#![no_std]
//! Leash: an on-chain spending policy for AI agents.
//!
//! The owner funds the contract and sets the rules. The agent can only move
//! money by calling `pay`, and every call is checked against the policy:
//! kill switch, expiry, merchant allowlist, per-payment cap, daily cap and
//! lifetime cap. Approved payments are sent straight from the contract to
//! the merchant; denied ones move nothing but are still recorded on-chain as
//! an event, so the owner gets a tamper-proof audit trail of what the agent
//! tried to do.
#![allow(deprecated)]

use soroban_sdk::{
    contract, contracterror, contractimpl, contracttype, symbol_short, token, Address, Env, String,
};

const DAY: u64 = 86_400;
const TTL_BUMP: u32 = 518_400; // ~30 days of ledgers
const TTL_THRESHOLD: u32 = 100_000;

#[contracttype]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Policy {
    pub daily_cap: i128,
    pub total_cap: i128,
    /// Unix seconds after which the agent can no longer spend. 0 = never.
    pub expires_at: u64,
    pub paused: bool,
}

#[contracttype]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Status {
    pub owner: Address,
    pub agent: Address,
    pub token: Address,
    pub policy: Policy,
    pub balance: i128,
    pub spent_today: i128,
    pub spent_total: i128,
    pub remaining_today: i128,
    pub payments: u32,
    pub denials: u32,
}

/// Why a payment was refused. Stable numbers so off-chain tools can map them.
#[contracttype]
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[repr(u32)]
pub enum Reason {
    Paused = 1,
    Expired = 2,
    MerchantNotAllowed = 3,
    OverPerPaymentCap = 4,
    OverDailyCap = 5,
    OverTotalCap = 6,
    InsufficientFunds = 7,
    InvalidAmount = 8,
}

#[contracttype]
#[derive(Clone, Debug, Eq, PartialEq)]
pub enum Decision {
    /// Payment sent. Carries what is left to spend today.
    Approved(i128),
    Denied(Reason),
}

#[contracterror]
#[derive(Copy, Clone, Debug, Eq, PartialEq, PartialOrd, Ord)]
#[repr(u32)]
pub enum Error {
    AlreadyInitialized = 1,
    NotInitialized = 2,
    InvalidAmount = 3,
    InvalidPolicy = 4,
}

#[contracttype]
#[derive(Clone)]
enum Key {
    Owner,
    Agent,
    Token,
    Policy,
    Day,
    SpentDay,
    SpentTotal,
    Payments,
    Denials,
    /// Per-merchant cap on a single payment. Present = allowlisted.
    Merchant(Address),
}

#[contract]
pub struct Leash;

fn get<V: soroban_sdk::TryFromVal<Env, soroban_sdk::Val>>(env: &Env, k: &Key) -> Option<V> {
    env.storage().instance().get(k)
}

fn bump(env: &Env) {
    env.storage().instance().extend_ttl(TTL_THRESHOLD, TTL_BUMP);
}

fn require_init(env: &Env) -> Result<(), Error> {
    if env.storage().instance().has(&Key::Owner) {
        Ok(())
    } else {
        Err(Error::NotInitialized)
    }
}

fn owner(env: &Env) -> Address {
    get(env, &Key::Owner).unwrap()
}

fn token_client(env: &Env) -> token::Client<'_> {
    let t: Address = get(env, &Key::Token).unwrap();
    token::Client::new(env, &t)
}

fn validate(p: &Policy) -> Result<(), Error> {
    if p.daily_cap <= 0 || p.total_cap <= 0 || p.daily_cap > p.total_cap {
        return Err(Error::InvalidPolicy);
    }
    Ok(())
}

/// Spent so far in the current UTC day, rolling the window over if needed.
fn spent_today(env: &Env) -> i128 {
    let today = env.ledger().timestamp() / DAY;
    let day: u64 = get(env, &Key::Day).unwrap_or(0);
    if day != today {
        0
    } else {
        get(env, &Key::SpentDay).unwrap_or(0)
    }
}

#[contractimpl]
impl Leash {
    /// One-time setup. `token` is the asset the agent spends (e.g. the native
    /// XLM Stellar Asset Contract, or USDC).
    pub fn init(
        env: Env,
        owner: Address,
        agent: Address,
        token: Address,
        policy: Policy,
    ) -> Result<(), Error> {
        if env.storage().instance().has(&Key::Owner) {
            return Err(Error::AlreadyInitialized);
        }
        owner.require_auth();
        validate(&policy)?;
        let s = env.storage().instance();
        s.set(&Key::Owner, &owner);
        s.set(&Key::Agent, &agent);
        s.set(&Key::Token, &token);
        s.set(&Key::Policy, &policy);
        bump(&env);
        env.events()
            .publish((symbol_short!("init"), owner, agent), policy);
        Ok(())
    }

    /// Anyone can top up the agent's budget.
    pub fn deposit(env: Env, from: Address, amount: i128) -> Result<(), Error> {
        require_init(&env)?;
        if amount <= 0 {
            return Err(Error::InvalidAmount);
        }
        from.require_auth();
        token_client(&env).transfer(&from, &env.current_contract_address(), &amount);
        bump(&env);
        env.events()
            .publish((symbol_short!("deposit"), from), amount);
        Ok(())
    }

    /// Owner: allowlist a merchant with a cap on any single payment to it.
    pub fn allow(env: Env, merchant: Address, max_per_payment: i128) -> Result<(), Error> {
        require_init(&env)?;
        owner(&env).require_auth();
        if max_per_payment <= 0 {
            return Err(Error::InvalidAmount);
        }
        env.storage()
            .instance()
            .set(&Key::Merchant(merchant.clone()), &max_per_payment);
        bump(&env);
        env.events()
            .publish((symbol_short!("allow"), merchant), max_per_payment);
        Ok(())
    }

    /// Owner: remove a merchant from the allowlist.
    pub fn revoke(env: Env, merchant: Address) -> Result<(), Error> {
        require_init(&env)?;
        owner(&env).require_auth();
        env.storage().instance().remove(&Key::Merchant(merchant.clone()));
        env.events().publish((symbol_short!("revoke"), merchant), ());
        Ok(())
    }

    /// Owner: change caps / expiry. Keeps the current pause state.
    pub fn set_limits(env: Env, daily_cap: i128, total_cap: i128, expires_at: u64) -> Result<(), Error> {
        require_init(&env)?;
        owner(&env).require_auth();
        let mut p: Policy = get(&env, &Key::Policy).unwrap();
        p.daily_cap = daily_cap;
        p.total_cap = total_cap;
        p.expires_at = expires_at;
        validate(&p)?;
        env.storage().instance().set(&Key::Policy, &p);
        bump(&env);
        env.events().publish((symbol_short!("limits"),), p);
        Ok(())
    }

    /// Owner: the kill switch. `true` freezes all agent spending instantly.
    pub fn set_paused(env: Env, paused: bool) -> Result<(), Error> {
        require_init(&env)?;
        owner(&env).require_auth();
        let mut p: Policy = get(&env, &Key::Policy).unwrap();
        p.paused = paused;
        env.storage().instance().set(&Key::Policy, &p);
        env.events().publish((symbol_short!("paused"),), paused);
        Ok(())
    }

    /// Owner: pull funds back out.
    pub fn withdraw(env: Env, to: Address, amount: i128) -> Result<(), Error> {
        require_init(&env)?;
        owner(&env).require_auth();
        if amount <= 0 {
            return Err(Error::InvalidAmount);
        }
        token_client(&env).transfer(&env.current_contract_address(), &to, &amount);
        env.events().publish((symbol_short!("withdraw"), to), amount);
        Ok(())
    }

    /// Agent: ask to pay a merchant. Never panics on a policy breach; it
    /// returns `Denied(reason)` and records the attempt, so even refusals
    /// leave an on-chain trail with a transaction hash.
    pub fn pay(env: Env, merchant: Address, amount: i128, memo: String) -> Result<Decision, Error> {
        require_init(&env)?;
        let agent: Address = get(&env, &Key::Agent).unwrap();
        agent.require_auth();
        bump(&env);

        let decision = Self::check(&env, &merchant, amount);
        match decision {
            Decision::Denied(reason) => {
                let n: u32 = get(&env, &Key::Denials).unwrap_or(0);
                env.storage().instance().set(&Key::Denials, &(n + 1));
                env.events().publish(
                    (symbol_short!("denied"), merchant),
                    (amount, reason as u32, memo),
                );
                Ok(Decision::Denied(reason))
            }
            Decision::Approved(_) => {
                let today = env.ledger().timestamp() / DAY;
                let new_day = spent_today(&env) + amount;
                let new_total: i128 = get::<i128>(&env, &Key::SpentTotal).unwrap_or(0) + amount;
                let s = env.storage().instance();
                s.set(&Key::Day, &today);
                s.set(&Key::SpentDay, &new_day);
                s.set(&Key::SpentTotal, &new_total);
                let n: u32 = get(&env, &Key::Payments).unwrap_or(0);
                s.set(&Key::Payments, &(n + 1));
                token_client(&env).transfer(&env.current_contract_address(), &merchant, &amount);
                let p: Policy = get(&env, &Key::Policy).unwrap();
                let left = p.daily_cap - new_day;
                env.events()
                    .publish((symbol_short!("paid"), merchant), (amount, memo));
                Ok(Decision::Approved(left))
            }
        }
    }

    /// Dry run: what would happen if the agent asked to pay this now?
    pub fn preview(env: Env, merchant: Address, amount: i128) -> Result<Decision, Error> {
        require_init(&env)?;
        Ok(Self::check(&env, &merchant, amount))
    }

    pub fn status(env: Env) -> Result<Status, Error> {
        require_init(&env)?;
        let p: Policy = get(&env, &Key::Policy).unwrap();
        let today = spent_today(&env);
        let tc = token_client(&env);
        Ok(Status {
            owner: owner(&env),
            agent: get(&env, &Key::Agent).unwrap(),
            token: get(&env, &Key::Token).unwrap(),
            balance: tc.balance(&env.current_contract_address()),
            spent_today: today,
            spent_total: get(&env, &Key::SpentTotal).unwrap_or(0),
            remaining_today: p.daily_cap - today,
            payments: get(&env, &Key::Payments).unwrap_or(0),
            denials: get(&env, &Key::Denials).unwrap_or(0),
            policy: p,
        })
    }

    /// Per-payment cap for a merchant, or None if not allowlisted.
    pub fn merchant_cap(env: Env, merchant: Address) -> Option<i128> {
        get(&env, &Key::Merchant(merchant))
    }
}

impl Leash {
    fn check(env: &Env, merchant: &Address, amount: i128) -> Decision {
        let p: Policy = get(env, &Key::Policy).unwrap();
        if amount <= 0 {
            return Decision::Denied(Reason::InvalidAmount);
        }
        if p.paused {
            return Decision::Denied(Reason::Paused);
        }
        if p.expires_at != 0 && env.ledger().timestamp() >= p.expires_at {
            return Decision::Denied(Reason::Expired);
        }
        let cap: Option<i128> = get(env, &Key::Merchant(merchant.clone()));
        let cap = match cap {
            None => return Decision::Denied(Reason::MerchantNotAllowed),
            Some(c) => c,
        };
        if amount > cap {
            return Decision::Denied(Reason::OverPerPaymentCap);
        }
        let today = spent_today(env);
        if today + amount > p.daily_cap {
            return Decision::Denied(Reason::OverDailyCap);
        }
        let total: i128 = get(env, &Key::SpentTotal).unwrap_or(0);
        if total + amount > p.total_cap {
            return Decision::Denied(Reason::OverTotalCap);
        }
        let bal = token_client(env).balance(&env.current_contract_address());
        if amount > bal {
            return Decision::Denied(Reason::InsufficientFunds);
        }
        Decision::Approved(p.daily_cap - today - amount)
    }
}

#[cfg(test)]
mod test;
