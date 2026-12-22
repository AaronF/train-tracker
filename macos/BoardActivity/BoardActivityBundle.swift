import ActivityKit
import SwiftUI
import WidgetKit

@main
struct BoardActivityBundle: WidgetBundle {
	init() {
		Look.registerFont()
	}

	var body: some Widget {
		BoardLiveActivity()
	}
}

/// The board as a Live Activity.
///
/// On a Mac without a Dynamic Island the menu bar shows the two compact views
/// side by side in a dark pill, and a click drops the banner view down under
/// it. The expanded and minimal views are for a Mac with a Dynamic Island.
struct BoardLiveActivity: Widget {
	var body: some WidgetConfiguration {
		ActivityConfiguration(for: BoardAttributes.self) { context in
			VStack(alignment: .leading, spacing: 8) {
				Text(context.state.station ?? context.attributes.station)
					.font(Look.font(13))
					.foregroundStyle(Look.amber.opacity(0.7))
				BoardTable(state: context.state, stale: context.isStale)
			}
			.frame(maxWidth: .infinity, alignment: .leading)
			.padding(.horizontal, 14)
			.padding(.vertical, 12)
			.activityBackgroundTint(Look.board)
			// A click on the board opens the app's window.
			.widgetURL(URL(string: "traintracker://board"))
		} dynamicIsland: { context in
			DynamicIsland {
				DynamicIslandExpandedRegion(.leading) {
					TrainMark(state: context.state, stale: context.isStale)
				}
				DynamicIslandExpandedRegion(.trailing) {
					Chip(state: context.state, stale: context.isStale)
				}
				DynamicIslandExpandedRegion(.bottom) {
					BoardTable(state: context.state, stale: context.isStale)
				}
			} compactLeading: {
				TrainMark(state: context.state, stale: context.isStale)
			} compactTrailing: {
				Chip(state: context.state, stale: context.isStale)
			} minimal: {
				TrainMark(state: context.state, stale: context.isStale)
			}
		}
	}
}

/// A train, lit green while one is there and amber while the board is live.
private struct TrainMark: View {
	let state: BoardAttributes.ContentState
	let stale: Bool

	var body: some View {
		Image(systemName: "tram.fill")
			.foregroundStyle(colour)
			.accessibilityLabel(state.headline)
	}

	private var colour: Color {
		if stale || state.link != .live { return .gray }
		return state.passing ? Look.green : Look.amber
	}
}

/// The few characters beside the train: "Passing", "Calling", a time or a headcode.
private struct Chip: View {
	let state: BoardAttributes.ContentState
	let stale: Bool

	var body: some View {
		if stale || state.link == .idle || state.link == .offline {
			Image(systemName: "pause.fill")
				.foregroundStyle(.gray)
				.accessibilityLabel(stale ? "Waiting for Train Tracker" : state.status)
		} else {
			Text(state.chip ?? "--:--")
				.font(Look.font(13))
				.foregroundStyle(state.passing ? Look.green : Look.amber)
				.opacity(state.link == .live && state.chip != nil ? 1 : Look.dimmed)
				.accessibilityHidden(true)
		}
	}
}
