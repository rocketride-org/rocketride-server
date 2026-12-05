// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

#pragma once

namespace rocketride {
// Boolean specialization of ErrorOr
template <>
class ErrorOr<bool> : public std::variant<std::monostate, Error, bool> {
public:
    // Alias our base class
    using Parent = std::variant<std::monostate, Error, bool>;

    // Publically declare our primary result type
    using ResultType = bool;

    // Use our bases constructors
    using Parent::Parent;

    // So we can be used as if we were a unique ptr
    using element_type = bool;

    decltype(auto) ccode() const & noexcept(false) {
        if (!std::holds_alternative<Error>(*this))
            throw APERR(Ec::Bug, "Access of ccode when no ccode present");
        return std::get<Error>(*this);
    }

    decltype(auto) ccode() && noexcept(false) {
        if (!std::holds_alternative<Error>(*this))
            throw APERR(Ec::Bug, "Access of ccode when no ccode present");
        return std::move(std::get<Error>(*this));
    }

    bool hasCcode() const noexcept {
        return std::holds_alternative<Error>(*this) && ccode().isSet();
    }

    bool hasValue() const noexcept { return std::holds_alternative<bool>(*this); }

    // Returns the ccode if set or the global singleton
    const Error &check() const noexcept {
        if (hasCcode()) return ccode();
        return detail::NoErrSingleton();
    }

    // This alias for check throw allows us to use Error and
    // ErrorOr<bool> throw semantics with the same syntax
    void operator*() noexcept(false) { checkThrow(); }

    // Throws if error set
    void checkThrow() const noexcept(false) {
        if (hasCcode()) throw ccode();
        return;
    }

    // Throws error if set or "unset error" bug otherwise
    [[noreturn]] void rethrow() const noexcept(false) { throw ccode(); }

    // Explicitly declare an assignment to an error, we do this so we can
    // return a ref to our derived self and not the base variant.
    decltype(auto) operator=(Error &&error) {
        Parent::operator=(std::move(error));
        return *this;
    }

    // To string operator for logging
    template <typename Buffer>
    void __toString(Buffer &buf) const noexcept {
        if (hasCcode())
            _tsb(buf, ccode());
        else if (hasValue())
            _tsbo(buf, value());
    }

    // Error casting (no non const ref access)
    explicit operator Error() const noexcept(false) { return check(); }

    // Value accessor, throws if ccode held
    bool value() const noexcept(false) {
        if (!hasValue()) throw ccode();
        return std::get<bool>(*this);
    }
};

}  // namespace rocketride
