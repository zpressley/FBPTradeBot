"""
Smart Data Pipeline for FBP
Uses DataSourceManager to determine which sources to update
"""

import os
import subprocess
import sys
from datetime import datetime

# Ensure project root is on sys.path so we can import data_source_manager
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(CURRENT_DIR)
if ROOT_DIR not in sys.path:
    sys.path.append(ROOT_DIR)

from data_source_manager import DataSourceManager, SeasonPhase

class SmartDataPipeline:
    """
    Intelligent data pipeline that only updates necessary sources
    based on current season phase
    """
    
    def __init__(self):
        self.manager = DataSourceManager()
        self.phase = self.manager.current_phase
        self.results = []
        self.yahoo_rosters_fresh = False
    
    def run_script(self, name: str, reason: str = ""):
        """Run a data pipeline script with logging.

        `name` can be either a bare filename (e.g. "update_yahoo_players.py"),
        which will be resolved under data_pipeline/, or a relative path that
        already includes a directory (e.g. "random/build_mlb_id_cache.py").
        """
        print(f"\n🚀 Running {name}...")
        if reason:
            print(f"   Reason: {reason}")
        
        # Determine script path
        if os.sep in name:
            script_path = name  # caller provided a relative path
        else:
            script_path = f"data_pipeline/{name}"
        
        try:
            result = subprocess.run(
                ["python3", script_path],
                capture_output=True,
                text=True,
                timeout=300
            )
            
            if result.returncode == 0:
                print(f"✅ {name} completed successfully")
                self.results.append((name, "SUCCESS", reason))
                return True
            else:
                print(f"❌ {name} failed:")
                print(result.stderr)
                self.results.append((name, "FAILED", reason))
                return False
                
        except subprocess.TimeoutExpired:
            print(f"⏱️ {name} timed out after 5 minutes")
            self.results.append((name, "TIMEOUT", reason))
            return False
        except Exception as e:
            print(f"❌ {name} error: {e}")
            self.results.append((name, "ERROR", reason))
            return False
    
    def update_player_bio_data(self):
        """
        Update player biographical data from MLB API + UPID
        Always runs to keep player database current
        """
        print("\n📋 UPDATING PLAYER BIOGRAPHICAL DATA")
        print("=" * 50)
        
        # MLB ID cache is now maintained by scripts/enrich_player_ids.py
        # and the UPID database. No Google Sheets dependency needed.
        
        print("✅ Player bio data updated")
    
    def update_roster_data(self):
        """
        Update roster data from appropriate source
        Yahoo in-season, Bot data offseason
        """
        print("\n👥 UPDATING ROSTER DATA")
        print("=" * 50)
        
        if self.manager.should_update_yahoo_rosters():
            # In-season: sync from Yahoo
            print("📊 Using Yahoo rosters (in-season)")
            self.yahoo_rosters_fresh = self.run_script(
                "update_yahoo_players.py",
                "Sync live Yahoo rosters"
            )
        else:
            # Offseason: use bot keeper data
            print("🤖 Using bot keeper data (offseason)")
            # Bot data is updated via Discord commands, not pipeline
            print("   (Bot keepers managed via Discord, no sync needed)")
        
        print("✅ Roster data updated")
    
    def update_prospect_data(self):
        """
        Update prospect data (always from bot)
        Includes service time tracking
        """
        print("\n🌱 UPDATING PROSPECT DATA")
        print("=" * 50)
        
        # Prospect roster tracking is handled by the in-season roster
        # sync (roster_sync.py) which detects call-ups and send-downs.
        # The standalone scripts were never implemented.
        print("   (Prospect tracking handled by roster_sync.py)")
        
        print("✅ Prospect data updated")
    
    def update_wizbucks(self):
        """Update WizBucks data.

        As of 2026, WizBucks are managed exclusively by the bot's
        on-chain ledger (update_wizbucks_ledger.py and in-season
        auction flows). The legacy Google Sheets sync is disabled to
        avoid stale data and broken credentials.
        """
        print("\n💰 UPDATING WIZBUCKS")
        print("=" * 50)
        print("ℹ️ Skipping Google Sheets sync; WizBucks now sourced from bot ledger only.")
        # Record a no-op result so the pipeline summary stays accurate.
        self.results.append(("update_wizbucks (skipped)", "SUCCESS", "Using bot ledger as source of truth"))
        print("✅ WizBucks step skipped (bot ledger is source of truth)")
    
    def update_standings(self):
        """
        Update standings from Yahoo
        Only relevant during fantasy season
        """
        if self.phase not in [SeasonPhase.IN_SEASON, SeasonPhase.PLAYOFFS]:
            print("\n📊 STANDINGS: Skipped (not in active season)")
            return
        
        print("\n📊 UPDATING STANDINGS")
        print("=" * 50)
        
        self.run_script(
            "save_standings.py",
            "Get current standings and matchups from Yahoo"
        )
        
        print("✅ Standings updated")
    
    def update_baselines(self):
        """
        Calculate league baselines from Yahoo stats.
        Writes daily snapshot to email-digest and league_baselines.json to fbp-hub.
        Only runs in-season when Yahoo rosters are active (requires yahoo_players.json).
        """
        print("\n📊 CALCULATING LEAGUE BASELINES")
        print("=" * 50)

        self.run_script(
            "./calculate_baselines.py",
            "Derive FBP+ baselines from rostered player stats"
        )

        print("✅ Baselines updated")

    def merge_all_data(self):
        """Merge data from all sources into combined_players.json.

        As of 2026, we no longer pull keeper/prospect data from the
        Google Sheets "Player Data" tab in the live pipeline. Combined
        players are built from bot-managed data (PAD, trades, auctions,
        graduation, etc.) plus Yahoo/MLB sources.
        """
        print("\n🔀 MERGING DATA SOURCES")
        print("=" * 50)
        
        sources = self.manager.get_combined_player_sources()
        
        print("📋 Source mapping:")
        for field, source in sources.items():
            print(f"   {field}: {source.value}")
        
        # Merge all sources using the configured data source manager.
        # Note: we intentionally DO NOT call update_hub_players.py here
        # anymore; Google Sheets is treated as a historical data source
        # only and is no longer part of the live pipeline.
        # This only runs out of season, when Yahoo's rosters are frozen. Tell
        # the merge to leave ownership alone (see merge_players.py).
        os.environ["FBP_KEEP_OWNERSHIP"] = "1"
        self.run_script(
            "merge_players.py",
            "Refresh player records without touching ownership"
        )
        
        print("✅ Data merged")

    def sync_rosters(self):
        """In-season roster sync: diff Yahoo rosters against combined_players.

        Replaces merge_all_data() during in-season phases. Applies
        targeted adds/drops, logs transactions, and enforces prospect
        rules instead of blindly overwriting ownership.
        """
        print("\n🔄 SYNCING YAHOO ROSTERS")
        print("=" * 50)

        # A failed pull leaves yesterday's (or last month's) rosters on disk.
        # Syncing against that undoes real trades: in August 2026 a broken
        # token left the file four weeks stale and the sync reverted the
        # deadline trades night after night.
        if not self.yahoo_rosters_fresh:
            print("⏭️  Skipped: the Yahoo roster pull failed, so the file on disk is stale")
            return

        self.run_script(
            "roster_sync.py",
            "Diff Yahoo rosters and apply targeted roster changes"
        )

        print("✅ Roster sync complete")
    
    def run_full_pipeline(self):
        """Run complete data update based on current phase"""
        print("=" * 60)
        print("🎯 FBP SMART DATA PIPELINE")
        print("=" * 60)
        
        # Print status
        self.manager.print_status_report()
        
        print("\n🔄 STARTING DATA UPDATE")
        print("=" * 60)
        
        start_time = datetime.now()
        
        # 1. Always update player bio data (MLB callups, trades, etc.)
        if self.manager.should_update_mlb_bio():
            self.update_player_bio_data()
        
        # 2. Update rosters from appropriate source
        self.update_roster_data()

        # 3. Calculate league baselines (in-season only, runs after yahoo_players.json is written)
        if self.manager.should_update_yahoo_rosters():
            self.update_baselines()

        # 4. Update prospect tracking (service time, roster status)
        self.update_prospect_data()
        
        # 4. Update WizBucks
        self.update_wizbucks()
        
        # 5. Update standings (only in-season)
        self.update_standings()
        
        # 6. Merge or sync rosters depending on season phase
        if self.manager.should_update_yahoo_rosters():
            self.sync_rosters()
        else:
            self.merge_all_data()
        
        # Summary
        end_time = datetime.now()
        duration = (end_time - start_time).total_seconds()
        
        print("\n" + "=" * 60)
        print("📊 PIPELINE SUMMARY")
        print("=" * 60)
        print(f"⏱️ Duration: {duration:.1f} seconds")
        print(f"📋 Scripts run: {len(self.results)}")
        print()
        
        success = sum(1 for _, status, _ in self.results if status == "SUCCESS")
        failed = sum(1 for _, status, _ in self.results if status != "SUCCESS")
        
        print(f"✅ Successful: {success}")
        if failed > 0:
            print(f"❌ Failed: {failed}")
            print("\n❌ FAILED SCRIPTS:")
            for name, status, reason in self.results:
                if status != "SUCCESS":
                    print(f"   • {name}: {status}")
        
        print("=" * 60)
        
        return failed == 0
    
    def run_offseason_only(self):
        """Run minimal updates for offseason"""
        print("\n❄️ OFFSEASON MODE - Minimal Updates")
        print("=" * 50)

        # Only update:
        # 1. MLB bio data (trades, signings)
        # 2. Merge with bot keeper data (WizBucks already tracked by bot)

        self.update_player_bio_data()
        # self.update_wizbucks()  # Legacy Sheets sync disabled; bot ledger is source of truth.
        self.merge_all_data()

        print("✅ Offseason update complete")
        return all(status == "SUCCESS" for _, status, _ in self.results)

    def run_preseason_draft_mode(self):
        """Run updates during draft periods (PAD, PPD, Keeper Draft)"""
        print("\n📝 DRAFT MODE - Extended Updates")
        print("=" * 50)

        # During drafts, need everything except Yahoo rosters. WizBucks
        # remain managed by the bot ledger, so we do not hit Google
        # Sheets here either.
        self.update_player_bio_data()
        # self.update_wizbucks()  # Legacy Sheets sync disabled.
        self.update_prospect_data()
        self.merge_all_data()

        print("✅ Draft mode update complete")
        return all(status == "SUCCESS" for _, status, _ in self.results)


def main():
    """Main pipeline execution.

    Returns a real process exit code: 0 only if every step that ran
    reported SUCCESS. Previously this function never looked at the
    success/failure of the pipeline it ran, so GitHub Actions reported
    green even when every Yahoo fetch failed (e.g. an expired OAuth
    token) — that's how the pipeline silently sat on stale data for
    weeks without anyone noticing.
    """
    # Rolling daily backup before any data mutations
    from data_pipeline.backup_data import run_daily
    run_daily()

    pipeline = SmartDataPipeline()

    # Determine which update mode to use
    phase = pipeline.manager.current_phase

    if phase == SeasonPhase.OFFSEASON_INITIAL:
        success = pipeline.run_offseason_only()
    elif phase in [SeasonPhase.PAD, SeasonPhase.PPD, SeasonPhase.KEEPER_DRAFT]:
        success = pipeline.run_preseason_draft_mode()
    else:
        success = pipeline.run_full_pipeline()

    if not success:
        print("\n🚨 Pipeline completed with one or more FAILED/ERROR/TIMEOUT steps.")

    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
