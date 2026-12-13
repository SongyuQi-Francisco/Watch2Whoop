import Foundation

/// Training cards on the training store (flag `training_cards`). Like the other plan edits these are not queued: adding a
/// card to the plan is checked against the banned exercises on the server, so it needs the server's answer.
extension TrainingStore {
  func trainingCards() async throws -> [TrainingCardSummary] {
    TrainingCardSummary.list(try await api.json(.get(TrainingCardAPI.list)))
  }

  func trainingCard(_ id: Int) async throws -> TrainingCardDetail? {
    TrainingCardDetail.parse(try await api.json(.get(TrainingCardAPI.card(id))))
  }

  // MARK: edits (nil = done, else what to show)

  func addCardToPlan(_ id: Int, body: [String: Any]) async -> String? {
    await cardCall(.post, TrainingCardAPI.plan(id), body, planChanged: true)
  }

  /// Out of every weekday of the weekly plan that holds it; the card stays.
  func removeCardFromPlan(_ id: Int) async -> String? {
    await cardCall(.delete, TrainingCardAPI.plan(id), nil, planChanged: true)
  }

  /// The card goes; what is already in the plan stays (the plan keeps a copy).
  func deleteCard(_ id: Int) async -> String? {
    await cardCall(.delete, TrainingCardAPI.card(id), nil, planChanged: false)
  }

  private func cardCall(_ method: APIRequest.Method, _ path: String, _ body: [String: Any]?, planChanged: Bool) async -> String? {
    if planChanged { await flushDraft() }
    do {
      let data = try body.map { try JSONSerialization.data(withJSONObject: $0) }
      // Sent once: a retry belongs to the user.
      _ = try await api.json(APIRequest(method: method, path: path, body: data, idempotent: false))
      if planChanged { await reloadPlan() }
      return nil
    } catch {
      return Self.message(error)
    }
  }
}
