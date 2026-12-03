// =============================================================================
// The engine's bootstrap, behind the exported engine_run() entry point
// =============================================================================

#include <infra.h>

#include <engine.h>

// Matches the engine_run declarations in engine.h
#if ROCKETRIDE_PLAT_WIN
using ArgChr = wchar_t;
#else
using ArgChr = char;
#endif

namespace {

// The engine itself, called by bootstrap with exceptions translated to errors
rocketride::ErrorCode engineMain() noexcept {
    using namespace rocketride;
    Error ccode;

    // NOTE: Temporary handle --verify option to workaround CI/CD failure (see OPS-6087)
    // TODO: Remove this once OPS-6087 is fixed.
    if (app::cmdline().argc() == 2 && app::cmdline().argv()[1] == "--verify"_tv)
        return rocketride::TaskEc::COMPLETED;

    // Init the engine
    ccode = rocketride::infra::init();

    // Run it if we inited it
    if (!ccode)
        ccode = rocketride::task::Main();

    // Output the exit code
    if (rocketride::config::monitor()) {
        MONCCODE(exit, ccode);
    } else {
        std::string message = _ts(ccode);
        std::cout << "Error: " << message << std::endl;
    }

    // Deinit the engine
    rocketride::infra::deinit();

    // Get the exit status
    if (ccode)
        return rocketride::TaskEc::END_CODE_ERROR;
    return rocketride::TaskEc::COMPLETED;
}

}  // namespace

extern "C" ENGINE_API int engine_run(int argc, const ArgChr** argv) noexcept {
    return ::rocketride::app::bootstrap(argc, argv, &engineMain);
}
