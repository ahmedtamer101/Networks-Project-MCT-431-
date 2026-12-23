// Remembers the last CAP ids that were accepted, plus whatever we answered.
// This is how a device makes sure the same id is executed at most once (Req. VIII).
// Header-only, no Arduino dependency.
#pragma once
#include <stdint.h>

namespace s7 {

template <typename T, int CAP = 32>
class IdTable {
 public:
  // Returns the stored record for this id, or nullptr if the id is new.
  T* find(uint32_t id) {
    for (int i = 0; i < CAP; i++)
      if (used_[i] && ids_[i] == id) return &val_[i];
    return nullptr;
  }
  // Remember a new id (overwrites the oldest entry). Returns its fresh record.
  T* add(uint32_t id) {
    int i = next_;
    next_ = (next_ + 1) % CAP;
    ids_[i] = id;
    used_[i] = true;
    val_[i] = T();
    return &val_[i];
  }

 private:
  uint32_t ids_[CAP] = {};
  bool used_[CAP] = {};
  T val_[CAP];
  int next_ = 0;
};

}  // namespace s7
