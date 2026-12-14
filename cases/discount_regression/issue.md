# Explicit zero discount changes the price

An explicitly supplied 0% discount must leave the subtotal unchanged. When the discount is omitted (`None`), the default is 10%. Other explicitly supplied percentages must still apply, and amounts are represented in integer cents. Keep the existing public function signature.
