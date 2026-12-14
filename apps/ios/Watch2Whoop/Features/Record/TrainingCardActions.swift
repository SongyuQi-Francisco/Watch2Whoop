import Foundation

/// Follow-along training on the training store (flag `training_cards`). Like the other plan edits these are not queued:
/// following a plan or adding a combo is checked against the banned exercises on the server, so it needs the server's answer.
extension TrainingStore {
  func trainingCards() async throws -> [TrainingCardSummary] {
    TrainingCardSummary.list(try await api.json(.get(TrainingCardAPI.list))["cards"])
  }

  func trainingCard(_ id: Int) async throws -> TrainingCardDetail? {
    TrainingCardDetail.parse(try await api.json(.get(TrainingCardAPI.card(id))))
  }

  /// The follow-along page again (a combo or a plan changed).
  func reloadFollow() async {
    guard cardsOn else { return }
    await pull([DocFetch(RecordDocs.follow, RecordAPI.follow)])
  }

  /// Clips of combos that are gone (a combo can be deleted in the chat) leave this phone. Only on the server's own list.
  func pruneClips() async {
    guard let clips, !clips.cards().isEmpty, let cards = try? await trainingCards() else { return }
    clips.prune(keeping: Set(cards.map(\.id)))
  }

  // MARK: edits (nil = done, else what to show)

  /// The weekly plan becomes this creator's plan: its combos on the chosen weekdays, the other days resting.
  func followPlan(_ id: Int, body: [String: Any]) async -> String? {
    await cardCall(.post, TrainingCardAPI.followPlan(id), body, planChanged: true)
  }

  func addCardToPlan(_ id: Int, body: [String: Any]) async -> String? {
    await cardCall(.post, TrainingCardAPI.plan(id), body, planChanged: true)
  }

  /// Out of every weekday of the weekly plan that holds it; the card stays.
  func removeCardFromPlan(_ id: Int) async -> String? {
    await cardCall(.delete, TrainingCardAPI.plan(id), nil, planChanged: true)
  }

  /// The card goes, with its clips on this phone; what is already in the plan stays (the plan keeps a copy).
  func deleteCard(_ id: Int) async -> String? {
    let error = await cardCall(.delete, TrainingCardAPI.card(id), nil, planChanged: false)
    if error == nil { clips?.remove(card: id) }
    return error
  }

  private func cardCall(_ method: APIRequest.Method, _ path: String, _ body: [String: Any]?, planChanged: Bool) async -> String? {
    if planChanged { await flushDraft() }
    do {
      let data = try body.map { try JSONSerialization.data(withJSONObject: $0) }
      // Sent once: a retry belongs to the user.
      _ = try await api.json(APIRequest(method: method, path: path, body: data, idempotent: false))
      if planChanged { await reloadPlan() }
      await reloadFollow()
      return nil
    } catch {
      return Self.message(error)
    }
  }
}
