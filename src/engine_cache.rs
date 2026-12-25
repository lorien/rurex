//! The matching engine and the search state it runs with.
//!
//! An [`Engine`] is a compiled `regex-automata` program plus the state a
//! search needs and that is expensive to rebuild: a [`meta::Cache`] (the
//! lazy DFA, the PikeVM scratch, ...) and a capture-group scratch,
//! together a `Bundle`. The `regex` crate keeps such caches in a pool
//! whose fast path belongs to one owner thread, so a pattern shared
//! across threads serves every thread but its owner through a mutex.
//! The engine owns its bundles instead.
//!
//! - **Handoff.** The engine has `SLOTS` cache-line-padded `AtomicPtr`
//!   slots, each holding at most one boxed bundle. A search takes a
//!   bundle out of a slot with an atomic swap, runs on it, and puts it
//!   back. Whoever holds a bundle owns it exclusively: no lock, no
//!   shared cache, and a hot pattern keeps a warm lazy DFA across
//!   threads, including threads that come and go (an `asyncio.to_thread`
//!   worker pool). Bundles are built on first use.
//! - **Busy path.** A search that finds every slot taken (`SLOTS` other
//!   searches hold them: concurrent searches on one engine, or closures
//!   nested inside one another on the same engine, since a nested search
//!   takes another free slot first and so reaches this path only from
//!   depth `SLOTS + 1`) falls back to a
//!   per-thread table of `TABLE_SLOTS` bundles with least-recently-used
//!   eviction, keyed by the engine's never-reused id. The search borrows
//!   its bundle out of the table and returns it afterwards. A stale
//!   entry of a dropped engine is never hit again; it ages out by
//!   eviction, or is freed when its thread exits.
//! - **Bounds.** At most `SLOTS` bundles per engine, freed with the
//!   engine, plus at most `TABLE_SLOTS` per thread for the busy path
//!   (those outlive the engine until evicted or the thread exits).
//!
//! `Engine` is over-aligned (128-byte slots). A `#[pyclass]` lives in a
//! `tp_alloc` object that is 16-byte aligned at best, so a pyclass must
//! hold an `Engine` behind a `Box`.
//!
//! A pattern owns up to three engines: the main one, the whole-haystack
//! `fullmatch` variant, and the start-anchored one. The
//! latter two are built lazily, so a pattern that never uses them pays
//! nothing for them.

use crate::counters::{self, Counter};
use crate::flags::Config;
use regex_automata::util::iter::Searcher;
use regex_automata::util::syntax;
use regex_automata::{Anchored, Input, MatchKind, PatternID, meta, util::captures::Captures};
use regex_syntax::hir::{Hir, Look};
use std::cell::RefCell;
use std::mem::ManuallyDrop;
use std::ptr;
use std::sync::atomic::{AtomicPtr, AtomicU64, Ordering};

/// The size limit on a compiled program, as `regex::builders` sets it.
const NFA_SIZE_LIMIT: Option<usize> = Some(10 * (1 << 20));

/// Bundles per engine. Four lets four concurrent searches on one shared
/// pattern each keep a warm cache; more concurrency uses the busy path.
const SLOTS: usize = 4;

/// Bundles a thread keeps for the busy path.
const TABLE_SLOTS: usize = 16;

/// Engine ids are never reused, so a busy-path table entry left by a
/// dropped engine can never be mistaken for a live one.
static NEXT_ID: AtomicU64 = AtomicU64::new(1);

/// What one search needs besides the program: a cache and scratch.
struct Bundle {
    cache: meta::Cache,
    locs: Locs,
}

impl Bundle {
    fn new(re: &meta::Regex) -> Self {
        // Built first, then counted: the counter counts bundles that exist,
        // so a construction that panics leaves no phantom one behind (the
        // rest of the guard around it is `Handoff::take`).
        let bundle = Bundle {
            cache: re.create_cache(),
            locs: Locs(re.create_captures()),
        };
        counters::add(Counter::Caches, 1);
        bundle
    }
}

/// Why the engine refused a pattern.
#[derive(Debug)]
pub struct BuildError {
    /// The message, as the `regex` crate words it.
    pub message: String,
    /// The compiled program exceeded the size limit. The pattern's syntax
    /// is fine, so there is nothing to explain from its text.
    pub size_limit: bool,
}

/// A compiled pattern that owns the caches it searches with.
pub struct Engine {
    meta: meta::Regex,
    handoff: Handoff<Bundle>,
    id: u64,
}

impl Engine {
    /// The engine configuration the `regex` crate gives its own engine
    /// (`regex::builders`), with the flag translation of `cfg`, so
    /// matches are identical. `bytes` selects byte patterns (no UTF-8
    /// requirement on the haystack or the matches).
    pub fn new(pattern: &str, cfg: &Config, bytes: bool) -> Result<Engine, BuildError> {
        Self::from_build(Self::builder(cfg, bytes, NFA_SIZE_LIMIT).build(pattern))
    }

    /// The engine for the same pattern and configuration as `new`, but
    /// matching only the whole haystack: the parsed pattern between `\A`
    /// and `\z`, which is what `fullmatch` runs.
    ///
    /// The wrap is on the parsed pattern, not on its text. Text such as
    /// `\A(?:` + pattern + `)\z` ends with the pattern's own last line, so
    /// under verbose mode a trailing comment swallows the closing
    /// `)\z`; the HIR has no text to swallow.
    ///
    /// The program is built with no size limit. The engine built by `new`
    /// from the same pattern has already passed `NFA_SIZE_LIMIT`, and the
    /// wrap adds two assertions, a constant: held to the limit again, a
    /// pattern just under it would compile and then fail in `fullmatch`.
    pub fn new_whole(pattern: &str, cfg: &Config, bytes: bool) -> Result<Engine, BuildError> {
        let hir = syntax::parse_with(pattern, &Self::syntax_config(cfg, bytes)).map_err(|e| {
            BuildError {
                message: e.to_string(),
                size_limit: false,
            }
        })?;
        let whole = Hir::concat(vec![Hir::look(Look::Start), hir, Hir::look(Look::End)]);
        Self::from_build(Self::builder(cfg, bytes, None).build_from_hir(&whole))
    }

    fn syntax_config(cfg: &Config, bytes: bool) -> syntax::Config {
        syntax::Config::new()
            .case_insensitive(cfg.case_insensitive)
            .multi_line(cfg.multi_line)
            .dot_matches_new_line(cfg.dot_matches_new_line)
            .ignore_whitespace(cfg.ignore_whitespace)
            .unicode(cfg.unicode)
            .utf8(!bytes)
    }

    fn builder(cfg: &Config, bytes: bool, nfa_size_limit: Option<usize>) -> meta::Builder {
        let mut builder = meta::Builder::new();
        builder
            .configure(
                // `regex::builders`' own defaults (`NFA_SIZE_LIMIT` and the
                // lines below), as of regex 1.13 and
                // regex-automata 0.4.18. The size-limit message is pinned by
                // `engine_agrees_with_the_regex_crate`; the hybrid cache
                // capacity is observable from no test at all. Re-check both
                // lines by hand on a crate bump, as `testing.md`'s re-check
                // step says.
                meta::Config::new()
                    .nfa_size_limit(nfa_size_limit)
                    .hybrid_cache_capacity(2 * (1 << 20))
                    .match_kind(MatchKind::LeftmostFirst)
                    .utf8_empty(!bytes),
            )
            .syntax(Self::syntax_config(cfg, bytes));
        builder
    }

    fn from_build(built: Result<meta::Regex, meta::BuildError>) -> Result<Engine, BuildError> {
        built
            .map(|meta| Engine {
                meta,
                handoff: Handoff::new(),
                id: NEXT_ID.fetch_add(1, Ordering::Relaxed),
            })
            .map_err(|e| {
                // The messages the `regex` crate gives for the same errors.
                let size_limit = e.size_limit();
                BuildError {
                    message: if let Some(limit) = size_limit {
                        format!("Compiled regex exceeds size limit of {limit} bytes.")
                    } else if let Some(syntax) = e.syntax_error() {
                        syntax.to_string()
                    } else {
                        e.to_string()
                    },
                    size_limit: size_limit.is_some(),
                }
            })
    }

    /// Number of capture groups including the implicit group 0.
    pub fn captures_len(&self) -> usize {
        self.meta.group_info().group_len(PatternID::ZERO)
    }

    /// Capture names by group index (index 0 unnamed).
    pub fn capture_names(&self) -> impl Iterator<Item = Option<&str>> {
        self.meta.group_info().pattern_names(PatternID::ZERO)
    }

    /// Run `f` with a handle on this engine, bound to a cache and
    /// capture-location scratch that nothing else uses for the duration.
    ///
    /// A closure that calls `with` on the same engine again takes another
    /// free slot; it takes the busy path only when every slot is held
    /// (`SLOTS` searches in flight on this engine, nested or concurrent).
    /// It never blocks and never shares a cache, however deep the nesting.
    #[inline]
    pub fn with<R>(&self, f: impl FnOnce(&Search<'_>, &mut Locs) -> R) -> R {
        match self.handoff.take(|| Bundle::new(&self.meta)) {
            Some(mut held) => self.drive(held.get(), f),
            None => self.busy(f),
        }
    }

    #[inline]
    fn drive<R>(&self, bundle: &mut Bundle, f: impl FnOnce(&Search<'_>, &mut Locs) -> R) -> R {
        let Bundle { cache, locs } = bundle;
        let search = Search {
            re: &self.meta,
            cache: RefCell::new(cache),
        };
        f(&search, locs)
    }

    /// The busy path: a bundle from this thread's table, lent for the
    /// duration of `f`. The bundle is out of the table while `f` runs, so
    /// `f` may call `with` again, at any depth: a nested busy level takes
    /// (or builds) a bundle of its own.
    #[cold]
    #[inline(never)]
    fn busy<R>(&self, f: impl FnOnce(&Search<'_>, &mut Locs) -> R) -> R {
        let bundle = BUSY
            .with(|table| table.borrow_mut().take(self.id))
            .unwrap_or_else(|| Box::new(Bundle::new(&self.meta)));
        let mut lent = Lent {
            id: self.id,
            bundle: ManuallyDrop::new(bundle),
        };
        self.drive(&mut lent.bundle, f)
    }
}

thread_local! {
    /// The busy path's per-thread bundles, keyed by engine id.
    static BUSY: RefCell<Table<Box<Bundle>>> = RefCell::new(Table::new());
}

/// A bundle lent from `BUSY`; returns itself to the table on drop, also
/// when the search panics.
struct Lent {
    id: u64,
    bundle: ManuallyDrop<Box<Bundle>>,
}

impl Drop for Lent {
    fn drop(&mut self) {
        // SAFETY: `drop` runs once and nothing reads `bundle` afterwards,
        // so this is the only move out of it.
        let bundle = unsafe { ManuallyDrop::take(&mut self.bundle) };
        // `Err` only while the thread is exiting; the bundle is then
        // dropped here.
        let _ = BUSY.try_with(|table| table.borrow_mut().put(self.id, bundle));
    }
}

/// A match span, like `regex::Match` without the haystack.
#[derive(Clone, Copy)]
pub struct Found {
    start: usize,
    end: usize,
}

impl Found {
    #[inline]
    pub fn start(&self) -> usize {
        self.start
    }

    #[inline]
    pub fn end(&self) -> usize {
        self.end
    }
}

/// Capture-group scratch, like `regex::CaptureLocations`.
pub struct Locs(Captures);

impl Locs {
    /// Span of group `i`, if it participated in the last match.
    #[inline]
    pub fn get(&self, i: usize) -> Option<(usize, usize)> {
        self.0.get_group(i).map(|s| (s.start, s.end))
    }

    /// The group count of the last match, or 0 while the scratch holds no
    /// match (a fresh bundle, or after a miss). To choose between the
    /// captures path and the find path, use `Search::groupless` instead.
    #[inline]
    pub fn len(&self) -> usize {
        self.0.group_len()
    }
}

/// An engine bound to the cache a search owns, as a closure of
/// [`Engine::with`] sees it. The haystack is `&str` for text patterns
/// and `&[u8]` for byte patterns.
pub struct Search<'a> {
    re: &'a meta::Regex,
    cache: RefCell<&'a mut meta::Cache>,
}

impl<'a> Search<'a> {
    /// Whether the pattern has no capture group besides the whole match.
    /// This is the pattern's, not the scratch's: `Locs::len` is 0 while the
    /// scratch holds no match, so it cannot answer for a fresh bundle or
    /// one whose last search missed.
    #[inline]
    pub fn groupless(&self) -> bool {
        self.re.captures_len() == 1
    }

    #[inline]
    pub fn is_match<H: AsRef<[u8]> + ?Sized>(&self, hay: &H) -> bool {
        let input = Input::new(hay.as_ref()).earliest(true);
        self.re
            .search_half_with(&mut self.cache.borrow_mut(), &input)
            .is_some()
    }

    /// Whether a match lies inside `hay[at..limit]`. Only that span is
    /// searched; look-around (`^`, `$`, `\b`) still reads the whole
    /// haystack. Say "yes" or "no" only: a search cut at `limit` can return
    /// a different match than the unbounded one (`abc|a`), so its match is
    /// not one to use. `at <= limit <= hay.len()` is required.
    #[inline]
    pub fn is_match_within<H: AsRef<[u8]> + ?Sized>(
        &self,
        hay: &H,
        at: usize,
        limit: usize,
    ) -> bool {
        let input = Input::new(hay.as_ref()).span(at..limit).earliest(true);
        self.re
            .search_half_with(&mut self.cache.borrow_mut(), &input)
            .is_some()
    }

    /// The leftmost-first match at or after `at`. `at` must not exceed
    /// the haystack length.
    #[inline]
    pub fn find_at<H: AsRef<[u8]> + ?Sized>(&self, hay: &H, at: usize) -> Option<Found> {
        let hay = hay.as_ref();
        let input = Input::new(hay).span(at..hay.len());
        self.re
            .search_with(&mut self.cache.borrow_mut(), &input)
            .map(|m| Found {
                start: m.start(),
                end: m.end(),
            })
    }

    /// Like `find_at`, for the match that starts exactly at `at`. The
    /// haystack before `at` stays visible to look-behind assertions.
    #[inline]
    pub fn find_anchored_at(&self, hay: &[u8], at: usize) -> Option<Found> {
        let input = Input::new(hay).span(at..hay.len()).anchored(Anchored::Yes);
        self.re
            .search_with(&mut self.cache.borrow_mut(), &input)
            .map(|m| Found {
                start: m.start(),
                end: m.end(),
            })
    }

    /// Like `find_at`, with the groups of the match written to `locs`.
    #[inline]
    pub fn captures_read_at<H: AsRef<[u8]> + ?Sized>(
        &self,
        locs: &mut Locs,
        hay: &H,
        at: usize,
    ) -> Option<Found> {
        let hay = hay.as_ref();
        self.captures(locs, Input::new(hay).span(at..hay.len()))
    }

    /// Like `captures_read_at`, for the match that starts exactly at
    /// `at`. The haystack before `at` stays visible to look-behind
    /// assertions.
    #[inline]
    pub fn captures_anchored_at(&self, locs: &mut Locs, hay: &[u8], at: usize) -> Option<Found> {
        self.captures(
            locs,
            Input::new(hay).span(at..hay.len()).anchored(Anchored::Yes),
        )
    }

    #[inline]
    fn captures(&self, locs: &mut Locs, input: Input<'_>) -> Option<Found> {
        self.re
            .search_captures_with(&mut self.cache.borrow_mut(), &input, &mut locs.0);
        locs.0.get_match().map(|m| Found {
            start: m.start(),
            end: m.end(),
        })
    }

    /// Non-overlapping matches, with the empty-match rules of
    /// `regex::Regex::find_iter`.
    pub fn find_iter<'s, 'h, H: AsRef<[u8]> + ?Sized>(&'s self, hay: &'h H) -> Matches<'s, 'a, 'h> {
        Matches {
            search: self,
            it: Searcher::new(Input::new(hay.as_ref())),
        }
    }
}

/// The iterator of [`Search::find_iter`].
pub struct Matches<'s, 'a, 'h> {
    search: &'s Search<'a>,
    it: Searcher<'h>,
}

impl Iterator for Matches<'_, '_, '_> {
    type Item = Found;

    fn next(&mut self) -> Option<Found> {
        let Matches { search, it } = self;
        it.advance(|input| Ok(search.re.search_with(&mut search.cache.borrow_mut(), input)))
            .map(|m| Found {
                start: m.start(),
                end: m.end(),
            })
    }
}

/// Marks a slot whose bundle has not been built yet. Never dereferenced.
const fn unbuilt<T>() -> *mut T {
    ptr::without_provenance_mut(1)
}

/// One slot per cache line pair: threads that swap on neighbouring
/// slots of one engine would otherwise bounce a single line between
/// cores (128 bytes covers Apple's line size and x86's adjacent-line
/// prefetch). Measured: four unpadded slots cost 4x at four workers.
#[repr(align(128))]
struct Padded<T>(AtomicPtr<T>);

/// `SLOTS` pointer slots. Each holds a `Box<T>` owned by the slot,
/// `unbuilt()`, or null while a search holds the bundle.
///
/// Invariant: a non-null pointer other than `unbuilt()` in a slot came
/// from `Box::into_raw` and is owned by the slot. `take` swaps the slot
/// to null and so becomes the only owner; `Held::drop` stores the box
/// back. A pointer is never dereferenced before the swap that removed it
/// from the slot, so no two threads touch one bundle, and the Release
/// store / Acquire swap pair publishes the bundle's contents.
struct Handoff<T: Send> {
    slots: [Padded<T>; SLOTS],
}

impl<T: Send> Handoff<T> {
    fn new() -> Self {
        Handoff {
            slots: std::array::from_fn(|_| Padded(AtomicPtr::new(unbuilt()))),
        }
    }

    /// A bundle from a free slot, built by `make` if the slot was never
    /// used; `None` when every slot is held.
    #[inline]
    fn take(&self, make: impl FnOnce() -> T) -> Option<Held<'_, T>> {
        let hint = hint();
        for k in 0..SLOTS {
            let slot = &self.slots[(hint + k) % SLOTS].0;
            // A held slot is null; look before paying for the swap.
            if slot.load(Ordering::Relaxed).is_null() {
                continue;
            }
            let p = slot.swap(ptr::null_mut(), Ordering::Acquire);
            if p.is_null() {
                continue;
            }
            // `p` is `unbuilt()` or, by the type's invariant, a
            // `Box::into_raw` pointer that the swap above removed from the
            // slot, so this guard is its only owner.
            let bundle = if p == unbuilt() {
                // The slot is null until the bundle exists, so a `make` that
                // unwinds must put the marker back: null means "a search
                // holds this slot", and nothing would ever clear it again.
                let mut rebuilt = Unbuilt { slot, armed: true };
                let bundle = Box::into_raw(Box::new(make()));
                rebuilt.armed = false;
                bundle
            } else {
                p
            };
            return Some(Held { slot, bundle });
        }
        None
    }
}

impl<T: Send> Drop for Handoff<T> {
    fn drop(&mut self) {
        for slot in &mut self.slots {
            let p = *slot.0.get_mut();
            if !p.is_null() && p != unbuilt() {
                // SAFETY: the type's invariant. `&mut self` means no
                // `Held` borrowing this handoff exists, so every slot
                // holds its bundle (or `unbuilt()`), owned by the slot.
                drop(unsafe { Box::from_raw(p) });
            }
        }
    }
}

/// A bundle taken from a slot; puts itself back on drop, also when the
/// search panics.
struct Held<'a, T> {
    slot: &'a AtomicPtr<T>,
    /// A `Box::into_raw` pointer this guard owns until it stores it back.
    bundle: *mut T,
}

impl<T> Held<'_, T> {
    #[inline]
    fn get(&mut self) -> &mut T {
        // SAFETY: `bundle` points to a live `T` that only this guard
        // reaches (see `Handoff`), and `&mut self` makes the borrow unique.
        unsafe { &mut *self.bundle }
    }
}

/// Restores a slot's `unbuilt()` marker if the bundle's construction
/// unwinds. The slot is cleared before `make` runs (so no two threads build
/// into it), and a null slot is what a search holding the bundle looks like;
/// without this guard a single panicking build would retire that slot for
/// the life of the engine, pushing every later search onto the busy path.
struct Unbuilt<'a, T> {
    slot: &'a AtomicPtr<T>,
    armed: bool,
}

impl<T> Drop for Unbuilt<'_, T> {
    fn drop(&mut self) {
        if self.armed {
            self.slot.store(unbuilt(), Ordering::Release);
        }
    }
}

impl<T> Drop for Held<'_, T> {
    fn drop(&mut self) {
        // The slot is null while this guard exists and only the guard
        // stores into it, so a plain store cannot overwrite a bundle.
        self.slot.store(self.bundle, Ordering::Release);
    }
}

/// Which slot a thread tries first, so threads spread over the slots.
#[inline]
fn hint() -> usize {
    static NEXT: AtomicU64 = AtomicU64::new(0);
    thread_local! {
        static HINT: usize = NEXT.fetch_add(1, Ordering::Relaxed) as usize;
    }
    HINT.with(|h| *h)
}

/// Up to `TABLE_SLOTS` bundles keyed by engine id, evicting the least
/// recently used. A search takes its bundle out and puts it back, so the
/// table is never borrowed while a search runs.
struct Table<T> {
    /// 0 = empty; ids start at 1.
    ids: [u64; TABLE_SLOTS],
    /// Counter value at the slot's last put; 0 for an empty slot, so
    /// those are filled first.
    stamps: [u64; TABLE_SLOTS],
    slots: [Option<T>; TABLE_SLOTS],
    tick: u64,
}

impl<T> Table<T> {
    fn new() -> Self {
        Table {
            ids: [0; TABLE_SLOTS],
            stamps: [0; TABLE_SLOTS],
            slots: std::array::from_fn(|_| None),
            tick: 0,
        }
    }

    /// Remove and return the bundle for `id`, if resident.
    fn take(&mut self, id: u64) -> Option<T> {
        let i = self.ids.iter().position(|&x| x == id)?;
        self.ids[i] = 0;
        self.stamps[i] = 0;
        self.slots[i].take()
    }

    /// Store `bundle` as the most recently used. If `id` is already
    /// resident (a nested search of the same engine finished first), the
    /// resident one is kept and `bundle` is dropped. A full table evicts
    /// its least recently used bundle.
    fn put(&mut self, id: u64, bundle: T) {
        self.tick += 1;
        let i = match self.ids.iter().position(|&x| x == id) {
            Some(i) => i,
            None => {
                let mut victim = 0;
                for (i, &stamp) in self.stamps.iter().enumerate() {
                    if stamp < self.stamps[victim] {
                        victim = i;
                    }
                }
                self.slots[victim] = Some(bundle);
                self.ids[victim] = id;
                victim
            }
        };
        self.stamps[i] = self.tick;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::flags::Config;
    use std::sync::Arc;
    use std::sync::atomic::AtomicUsize;

    /// A payload that counts how many are alive and how many were built.
    struct Probe {
        alive: Arc<AtomicUsize>,
    }

    impl Probe {
        fn new(alive: &Arc<AtomicUsize>) -> Probe {
            alive.fetch_add(1, Ordering::SeqCst);
            Probe {
                alive: Arc::clone(alive),
            }
        }
    }

    impl Drop for Probe {
        fn drop(&mut self) {
            self.alive.fetch_sub(1, Ordering::SeqCst);
        }
    }

    /// What an engine answers over `haystacks`: its capture count and the
    /// spans of every non-overlapping match, or the build error.
    type Answer = Result<(usize, Vec<Vec<(usize, usize)>>), String>;

    fn engine_answer(built: Result<Engine, BuildError>, haystacks: &[&str]) -> Answer {
        built.map_err(|e| e.message).map(|engine| {
            let spans = haystacks
                .iter()
                .map(|hay| {
                    engine.with(|search, _| {
                        search
                            .find_iter(hay)
                            .map(|m| (m.start(), m.end()))
                            .collect()
                    })
                })
                .collect();
            (engine.captures_len(), spans)
        })
    }

    /// `Engine::new` restates the configuration `regex::RegexBuilder`
    /// applies to its own engine (size limit, cache capacity, match kind,
    /// UTF-8 modes). The two must accept the same patterns, word their
    /// errors alike and find the same matches under every flag the
    /// binding sets, for `str` and for `bytes` patterns. Patterns that can
    /// match empty, over haystacks with multi-byte characters, are what
    /// `utf8_empty` changes: in text mode an empty match never splits a
    /// character.
    #[test]
    fn engine_agrees_with_the_regex_crate() {
        let patterns = [
            r"\w+",
            r"(?P<w>[a-z]+)(\d*)",
            r"^\w+$",
            r"a.b",
            r"é+|\bx\b",
            r"a b # c",
            r"a*",
            r"\b",
            r"(?:)",
            r"(unclosed",
            r"\pL{1000}", // exceeds the size limit with Unicode on
        ];
        let haystacks = [
            "",
            "abc 123\nab\nxyz",
            "a\nb a.b Éé x",
            "ab ÿ 12",
            "é",
            "aé€b",
        ];
        for pattern in patterns {
            for bits in 0..32u8 {
                // The oversized pattern is slow to reject; two flag sets
                // (Unicode off and on) are enough for it.
                if pattern.contains("1000") && bits & !16 != 0 {
                    continue;
                }
                let cfg = Config {
                    case_insensitive: bits & 1 != 0,
                    multi_line: bits & 2 != 0,
                    dot_matches_new_line: bits & 4 != 0,
                    ignore_whitespace: bits & 8 != 0,
                    unicode: bits & 16 != 0,
                    ..Config::default()
                };
                let text = regex::RegexBuilder::new(pattern)
                    .case_insensitive(cfg.case_insensitive)
                    .multi_line(cfg.multi_line)
                    .dot_matches_new_line(cfg.dot_matches_new_line)
                    .ignore_whitespace(cfg.ignore_whitespace)
                    .unicode(cfg.unicode)
                    .build()
                    .map(|re| {
                        let spans = haystacks
                            .iter()
                            .map(|h| re.find_iter(h).map(|m| (m.start(), m.end())).collect())
                            .collect();
                        (re.captures_len(), spans)
                    })
                    .map_err(|e| e.to_string());
                assert_eq!(
                    engine_answer(Engine::new(pattern, &cfg, false), &haystacks),
                    text,
                    "str {pattern:?} with {bits:#07b}"
                );
                let bytes = regex::bytes::RegexBuilder::new(pattern)
                    .case_insensitive(cfg.case_insensitive)
                    .multi_line(cfg.multi_line)
                    .dot_matches_new_line(cfg.dot_matches_new_line)
                    .ignore_whitespace(cfg.ignore_whitespace)
                    .unicode(cfg.unicode)
                    .build()
                    .map(|re| {
                        let spans = haystacks
                            .iter()
                            .map(|h| {
                                re.find_iter(h.as_bytes())
                                    .map(|m| (m.start(), m.end()))
                                    .collect()
                            })
                            .collect();
                        (re.captures_len(), spans)
                    })
                    .map_err(|e| e.to_string());
                assert_eq!(
                    engine_answer(Engine::new(pattern, &cfg, true), &haystacks),
                    bytes,
                    "bytes {pattern:?} with {bits:#07b}"
                );
            }
        }
    }

    /// `new_whole` matches the whole haystack or nothing, whether or not
    /// the pattern's last line is a verbose comment, and keeps the
    /// pattern's captures (the leftmost-first preference inside the wrap
    /// is the pattern's own).
    #[test]
    fn new_whole_matches_the_whole_haystack_only() {
        let verbose = Config {
            ignore_whitespace: true,
            ..Config::default()
        };
        let plain = Config::default();
        for (pattern, cfg, hay, whole) in [
            ("a|ab # c", &verbose, "ab", Some((0, 2))),
            ("a|ab # c", &verbose, "abc", None),
            ("a|ab", &plain, "ab", Some((0, 2))),
            ("a|ab # c", &plain, "ab", None),
            ("a|ab # c", &plain, "ab # c", Some((0, 6))),
            ("(a)|(ab) #", &verbose, "ab", Some((0, 2))),
        ] {
            let engine = Engine::new_whole(pattern, cfg, false).unwrap();
            let found = engine.with(|search, _| search.find_iter(hay).next());
            assert_eq!(
                found.map(|m| (m.start(), m.end())),
                whole,
                "{pattern:?} on {hay:?}"
            );
            let plain_groups = Engine::new(pattern, cfg, false).unwrap().captures_len();
            assert_eq!(engine.captures_len(), plain_groups, "{pattern:?}");
        }
    }

    #[test]
    fn handoff_reuses_the_bundle_it_gets_back() {
        let alive = Arc::new(AtomicUsize::new(0));
        let h: Handoff<Probe> = Handoff::new();
        for _ in 0..10 {
            drop(h.take(|| Probe::new(&alive)).expect("a free slot"));
        }
        // One bundle was built once and kept in its slot.
        assert_eq!(alive.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn handoff_is_busy_once_every_slot_is_held() {
        let alive = Arc::new(AtomicUsize::new(0));
        let h: Handoff<Probe> = Handoff::new();
        let held: Vec<_> = (0..SLOTS)
            .map(|_| h.take(|| Probe::new(&alive)).expect("a free slot"))
            .collect();
        assert!(h.take(|| Probe::new(&alive)).is_none());
        assert_eq!(alive.load(Ordering::SeqCst), SLOTS);
        drop(held);
        assert!(h.take(|| Probe::new(&alive)).is_some());
    }

    #[test]
    fn dropping_a_handoff_frees_its_bundles() {
        let alive = Arc::new(AtomicUsize::new(0));
        let h: Handoff<Probe> = Handoff::new();
        let held: Vec<_> = (0..SLOTS)
            .map(|_| h.take(|| Probe::new(&alive)).expect("a free slot"))
            .collect();
        drop(held);
        assert_eq!(alive.load(Ordering::SeqCst), SLOTS);
        drop(h);
        assert_eq!(alive.load(Ordering::SeqCst), 0);
    }

    #[test]
    fn dropping_an_unused_handoff_frees_nothing_and_touches_nothing() {
        // The never-built marker is not a real pointer; dropping it must
        // not dereference it.
        drop(Handoff::<Probe>::new());
    }

    #[test]
    fn a_panicking_search_returns_its_bundle() {
        let alive = Arc::new(AtomicUsize::new(0));
        let h: Handoff<Probe> = Handoff::new();
        let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _held = h.take(|| Probe::new(&alive)).expect("a free slot");
            panic!("search failed");
        }));
        assert!(r.is_err());
        // The bundle is back in its slot, not leaked and not lost.
        assert_eq!(alive.load(Ordering::SeqCst), 1);
        drop(h);
        assert_eq!(alive.load(Ordering::SeqCst), 0);
    }

    #[test]
    fn a_panicking_build_gives_the_slot_back() {
        let alive = Arc::new(AtomicUsize::new(0));
        let h: Handoff<Probe> = Handoff::new();
        for round in 0..SLOTS {
            let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                h.take(|| {
                    panic!("bundle build failed");
                    #[allow(unreachable_code)]
                    Probe::new(&alive)
                })
            }));
            assert!(r.is_err(), "round {round}");
        }
        assert_eq!(alive.load(Ordering::SeqCst), 0);
        // Every slot was cleared before its `make` ran. Without the guard
        // they all stay null, and every later `take` reads null as "a search
        // holds this slot": the engine loses them for good and every search
        // takes the busy path.
        assert!(
            h.take(|| Probe::new(&alive)).is_some(),
            "the slots were never given back"
        );
        assert_eq!(alive.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn handoff_never_gives_one_bundle_to_two_threads() {
        struct Exclusive(std::sync::atomic::AtomicBool);
        let h: Handoff<Exclusive> = Handoff::new();
        std::thread::scope(|s| {
            for _ in 0..8 {
                s.spawn(|| {
                    for _ in 0..20_000 {
                        if let Some(mut held) =
                            h.take(|| Exclusive(std::sync::atomic::AtomicBool::new(false)))
                        {
                            let b = held.get();
                            assert!(!b.0.swap(true, Ordering::Relaxed), "bundle shared");
                            std::hint::spin_loop();
                            b.0.store(false, Ordering::Relaxed);
                        }
                    }
                });
            }
        });
    }

    /// Run `with` nested `depth` levels deep; every level searches a
    /// haystack of its own length and the sum of the match ends comes back.
    fn nested(engine: &Engine, depth: usize) -> usize {
        engine.with(|search, locs| {
            let inner = if depth > 1 {
                nested(engine, depth - 1)
            } else {
                0
            };
            let hay = "a".repeat(depth);
            let found = search
                .captures_read_at(locs, &hay, 0)
                .expect("a+ matches its haystack");
            assert_eq!(locs.get(0), Some((0, depth)));
            inner + found.end()
        })
    }

    #[test]
    fn nested_with_runs_past_the_slots_at_any_depth() {
        // Levels beyond `SLOTS` find every slot held and take the busy
        // path, which must itself tolerate being entered while a busy
        // level is running.
        let engine = Engine::new("a+", &Config::default(), false).expect("compiles");
        for depth in [1, SLOTS, SLOTS + 1, SLOTS + 6, 2 * TABLE_SLOTS] {
            assert_eq!(nested(&engine, depth), depth * (depth + 1) / 2);
        }
    }

    #[test]
    fn a_panic_on_the_busy_path_returns_its_bundle() {
        let engine = Engine::new("a+", &Config::default(), false).expect("compiles");
        fn dive(engine: &Engine, depth: usize) {
            engine.with(|_, _| {
                if depth == 0 {
                    panic!("search failed");
                }
                dive(engine, depth - 1);
            })
        }
        let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| dive(&engine, SLOTS + 2)));
        assert!(r.is_err());
        assert_eq!(nested(&engine, SLOTS + 3), (SLOTS + 3) * (SLOTS + 4) / 2);
    }

    #[test]
    fn nested_with_across_two_engines() {
        let a = Engine::new("a+", &Config::default(), false).expect("compiles");
        let b = Engine::new("a+", &Config::default(), false).expect("compiles");
        fn go(a: &Engine, b: &Engine, depth: usize) -> usize {
            if depth == 0 {
                return 0;
            }
            let (outer, inner) = if depth % 2 == 0 { (a, b) } else { (b, a) };
            outer.with(|search, _| {
                let hay = "a".repeat(depth);
                search.find_at(&hay, 0).expect("matches").end() + go(inner, outer, depth - 1)
            })
        }
        assert_eq!(go(&a, &b, 14), 14 * 15 / 2);
    }

    #[test]
    fn table_evicts_the_least_recently_used_id() {
        let alive = Arc::new(AtomicUsize::new(0));
        let mut t: Table<Probe> = Table::new();
        for id in 1..=TABLE_SLOTS as u64 {
            t.put(id, Probe::new(&alive));
        }
        // Use id 1 again, so id 2 is now the least recently used.
        let one = t.take(1).expect("id 1 is resident");
        t.put(1, one);
        t.put(100, Probe::new(&alive));
        assert_eq!(alive.load(Ordering::SeqCst), TABLE_SLOTS);
        assert!(t.take(2).is_none(), "id 2 was evicted");
        assert!(t.take(1).is_some(), "id 1 survived");
        assert!(t.take(100).is_some());
    }

    #[test]
    fn table_take_removes_the_bundle_and_frees_its_slot() {
        let alive = Arc::new(AtomicUsize::new(0));
        let mut t: Table<Probe> = Table::new();
        for id in 1..=TABLE_SLOTS as u64 {
            t.put(id, Probe::new(&alive));
        }
        let lent = t.take(5).expect("resident");
        assert!(t.take(5).is_none());
        // The freed slot takes the next id; nothing else is evicted.
        t.put(99, Probe::new(&alive));
        for id in (1..=TABLE_SLOTS as u64).filter(|&id| id != 5) {
            assert!(t.take(id).is_some(), "id {id} still resident");
        }
        drop(lent);
    }

    #[test]
    fn table_keeps_the_resident_bundle_when_an_id_is_put_twice() {
        let alive = Arc::new(AtomicUsize::new(0));
        let mut t: Table<Probe> = Table::new();
        t.put(7, Probe::new(&alive));
        t.put(7, Probe::new(&alive));
        assert_eq!(alive.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn table_cycling_past_its_size_stays_bounded() {
        let alive = Arc::new(AtomicUsize::new(0));
        let mut t: Table<Probe> = Table::new();
        for round in 0..3 {
            for id in 1..=(TABLE_SLOTS as u64 * 2) {
                t.put(id + round, Probe::new(&alive));
            }
        }
        assert_eq!(alive.load(Ordering::SeqCst), TABLE_SLOTS);
    }
}
