import CoreText
import SwiftUI

/// The departure-board look, as in web/assets/src/css/main.css and the Android
/// app: black and amber in both themes, in the Doto dot-matrix typeface.
enum Look {
	static let board = Color(red: 0x0A / 255.0, green: 0x0A / 255.0, blue: 0x0A / 255.0)
	static let amber = Color(red: 1, green: 0xB0 / 255.0, blue: 0)
	static let green = Color(red: 0x6E / 255.0, green: 0xE0 / 255.0, blue: 0x3C / 255.0)

	/// Positions are only trustworthy while updates are arriving.
	static let dimmed = 110.0 / 255.0

	/// Doto is one width for every character: this much of the font size.
	static let advance = 0.6

	/// The file's default weight is its heaviest, which is the one the web UI uses.
	static func font(_ size: CGFloat) -> Font {
		.custom("Doto-Black", fixedSize: size)
	}

	/// The font is copied into each bundle at build time (Config/embed.sh).
	static func registerFont() {
		guard let url = Bundle.main.url(forResource: "doto", withExtension: "ttf") else { return }
		CTFontManagerRegisterFontsForURL(url as CFURL, .process, nil)
	}
}

/// The rows of the board, then what is wrong if it is not live.
struct BoardTable: View {
	let state: BoardAttributes.ContentState
	/// The app has stopped refreshing the activity.
	var stale = false
	var size: CGFloat = 13

	private var live: Bool { state.link == .live && !stale }

	private var warning: String? {
		if stale { return "Waiting for Train Tracker." }
		return state.rows.isEmpty || state.link != .live ? state.status : nil
	}

	var body: some View {
		VStack(alignment: .leading, spacing: size * 0.3) {
			if !state.rows.isEmpty {
				// On one line each when the board is wide enough, otherwise
				// with the service underneath, as on the phone.
				ViewThatFits(in: .horizontal) {
					rows(wide: true)
					rows(wide: false)
				}
				.opacity(live ? 1 : Look.dimmed)
			}
			if let warning {
				Text(warning)
					.foregroundStyle(Look.amber)
					.fixedSize(horizontal: false, vertical: true)
			}
		}
		.font(Look.font(size))
		// The glow of lit LEDs.
		.shadow(color: Look.amber.opacity(0.45), radius: size * 0.2)
		.accessibilityElement(children: .ignore)
		.accessibilityLabel(([state.headline] + (warning.map { [$0] } ?? [])).joined(separator: ". "))
	}

	private func rows(wide: Bool) -> some View {
		VStack(alignment: .leading, spacing: size * 0.25) {
			ForEach(Array(state.rows.enumerated()), id: \.offset) { _, row in
				HStack(alignment: .firstTextBaseline, spacing: size * Look.advance) {
					Text(row.position)
						.frame(width: size * Look.advance * 3, alignment: .leading)
					if let headcode = row.headcode {
						if wide {
							Text(train(headcode, row)).lineLimit(1).fixedSize()
							Text(row.description).lineLimit(1).fixedSize()
							Spacer(minLength: size)
							status(row)
						} else {
							VStack(alignment: .leading, spacing: 0) {
								HStack(alignment: .firstTextBaseline) {
									Text(train(headcode, row)).lineLimit(1).fixedSize()
									Spacer(minLength: size)
									status(row)
								}
								Text(row.description).lineLimit(1)
							}
						}
					} else {
						Text(row.description).lineLimit(1)
						Spacer(minLength: 0)
					}
				}
			}
		}
		.foregroundStyle(Look.amber)
	}

	/// "6D34 North"
	private func train(_ headcode: String, _ row: BoardAttributes.Row) -> String {
		[headcode, row.direction].compactMap(\.self).joined(separator: " ")
	}

	private func status(_ row: BoardAttributes.Row) -> some View {
		Text(row.status)
			.foregroundStyle(row.passing ? Look.green : Look.amber)
			.fixedSize()
	}
}
