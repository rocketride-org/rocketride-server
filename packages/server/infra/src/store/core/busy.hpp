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

//-------------------------------------------------------------------------
/// @details
///		The engine's busy CPU: the CPU this process uses while at least one
///		pipe is out, across every endpoint. Every binding passes through
///		IServiceEndpoint::getPipe and putPipe (a request, a listener's
///		binding, a scan's item), so the two count the pipes out, and the
///		process's own CPU clock is read when the count leaves and returns
///		to zero. CPU the process uses while no pipe is out is never
///		counted: an idle engine is not charged.
///
///		The clock is the process's: every thread's user and system time,
///		native threads included; a thread blocked on I/O or a lock does not
///		advance it. Child processes have clocks of their own and are not in
///		it.
//-------------------------------------------------------------------------
namespace rocketride::store::busy {

//-------------------------------------------------------------------------
/// @details
///		A pipe was marked busy (handed out). Call under the endpoint's stack
///		lock, beside the flag.
//-------------------------------------------------------------------------
void pipeBusy() noexcept;

//-------------------------------------------------------------------------
/// @details
///		A pipe was marked not busy (put back). Call under the endpoint's
///		stack lock, beside the flag.
//-------------------------------------------------------------------------
void pipeIdle() noexcept;

//-------------------------------------------------------------------------
/// @details
///		The process's CPU while at least one pipe was out, including the
///		period still open: a running total in nanoseconds. A period whose
///		clock could not be read at its start or its end adds nothing.
//-------------------------------------------------------------------------
uint64_t busyCpuNs() noexcept;

//-------------------------------------------------------------------------
/// @details
///		The CPU every thread of this process has used since it started, in
///		nanoseconds; 0 when the clock cannot be read.
//-------------------------------------------------------------------------
uint64_t processCpuNs() noexcept;

//-------------------------------------------------------------------------
/// @details
///		A clock the counter can read in place of the process's: it stores
///		the CPU in nanoseconds and returns true, or returns false when it
///		could not be read.
//-------------------------------------------------------------------------
using Clock = bool (*)(uint64_t &ns) noexcept;

//-------------------------------------------------------------------------
/// @details
///		Replace the clock the counter reads, so a unit test can model a
///		failed read; nullptr restores the process's. Change it only while
///		no pipe is out: a period is never measured across two clocks.
//-------------------------------------------------------------------------
void setClock(Clock clock) noexcept;

}  // namespace rocketride::store::busy
