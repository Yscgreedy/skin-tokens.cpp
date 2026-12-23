# These tests use assert() both to check results and to invoke operations.
# Keep their checks active in optimized builds without changing library flags.
if(MSVC)
  add_compile_options(/UNDEBUG)
else()
  add_compile_options(-UNDEBUG)
endif()

add_test(NAME skintokens-cli-startup
  COMMAND "${CMAKE_COMMAND}" "-DCLI=$<TARGET_FILE:skintokens-cli>"
          -P "${CMAKE_CURRENT_SOURCE_DIR}/cli_startup.cmake")

add_executable(skintokens-api-test api_test.cpp)
target_link_libraries(skintokens-api-test PRIVATE skintokens::skintokens)
add_test(NAME skintokens-api-test COMMAND skintokens-api-test)

add_executable(skintokens-c-api-test c_api_test.c)
target_link_libraries(skintokens-c-api-test PRIVATE skintokens::skintokens)
add_test(NAME skintokens-c-api-test COMMAND skintokens-c-api-test)

# Compile the exact production integration source into a small fixture test so
# final learned-joint selection is covered without downloading model weights.
add_executable(skintokens-binding-test binding_test.cpp ../src/binding.cpp)
target_include_directories(skintokens-binding-test PRIVATE ../src ../include)
add_test(NAME skintokens-binding-test COMMAND skintokens-binding-test)

add_executable(skintokens-tokenizer-test tokenizer_test.cpp ../src/tokenizer.cpp)
target_include_directories(skintokens-tokenizer-test PRIVATE ../src ../include)
target_link_libraries(skintokens-tokenizer-test PRIVATE ggml)
add_test(NAME skintokens-tokenizer-test COMMAND skintokens-tokenizer-test)

add_executable(skintokens-geometric-test geometric_binding_test.cpp)
target_link_libraries(skintokens-geometric-test PRIVATE skintokens::skintokens)
add_test(NAME skintokens-geometric-test COMMAND skintokens-geometric-test)
add_test(NAME skintokens-geometric-cli
  COMMAND "${CMAKE_COMMAND}" "-DCLI=$<TARGET_FILE:skintokens-cli>"
          "-DFIXTURE=$<TARGET_FILE:skintokens-geometric-test>"
          -P "${CMAKE_CURRENT_SOURCE_DIR}/geometric_cli.cmake")
